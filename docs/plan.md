# Plan consolidé — pipeline de traduction SOTA, toute paire de langues

**Date** : 27/10/2026 · **Statut** : **plan unique en vigueur** pour tout le travail restant
sur la qualité, le nommage, la validation et l'évaluation. Suivi d'état : `docs/CHECKLIST.md`
(seule checklist du projet).

**Ce document remplace** `plan-qualite-pipeline.md`, `plan-validation-hypotheses.md` et
`plan-nommage-entites.md` (supprimés le 27/10 après fusion ; le nommage est livré,
seules ses décisions et son protocole d'évaluation subsistent ici), ainsi que la liste
« SOTA avancé C3 » de `rapport.md`. Il intègre les résolutions de l'audit de cohérence du
27/10 (§2). Les invariants d'`AGENTS.md` priment sur tout ce qui suit : en cas de conflit,
l'invariant l'emporte et le conflit est signalé.

**Rappel de portée** : le pipeline traduit de **toute langue vers toute langue**
(`factory/languages.py` = point d'extension par profil). Aucune correction ne code une règle
par paire de langues ; zh→fr reste le cas de référence et le test de non-régression.

---

## 0. Où en est-on (27/10/2026)

| Bloc | État | Détail |
|---|---|---|
| Socle (ingestion, pré-passe, traduction, QA, export, orchestration, webui, séries, couche LiteLLM) | **Livré** | `CHECKLIST.md` §1–§8 |
| Nommage des entités (`N1`–`N11`) | **Livré** | décisions §4.2 ; jeu annote zh->fr livre 02/12 ; ablations (a)-(d) mesurees le 02/12/2026 (section 7) ; D-N11 (05/12) ferme le caveat de perimetre namer |
| Lot A (corrections de correction) | **Livre** | `A-1`...`A-8` ; marge de seconde chance mesuree le 02/12/2026 (A/B 23 fenetres : 0,05 inatteignable, gain brut non significatif) |
| Lot B (QA SOTA) | **Livré** | `B-1`...`B-9` (B-6/B-7/B-8/B-9 clôturés 30/10) ; constantes de routage migrées dans `Settings` (01/12) ; reste : écriture des jeux datés par `B-8` |
| Lots C, D (D-9 inclus), E, F, G | **Livré** | §5 : J5 04/11, J6 05/11, D-9 05/11, J7 05/11, J8 06/11 |
| Validation des hypotheses | `V-1`...`V-8`, `V-8a`, `V-11`, `V-14`, `V-15` livres ; `V-13` : corpus latin ferme 02/12, mesure combinee 08/12 (`2cb05c8`, `7638ed4`) et promotion conditionnelle de `target_language_id` | `V-10a` (CLI `probe`) livre 01/12 ; `V-10b` (onglet « Sondes ») livre 02/12 ; `V-9` : instrument livre 02/12, mesure LLM reelle en campagne separee ; `V-12` tranche 02/12 (aligneur paragraphe adopte pour l'evaluation, cf. `docs/decisions/2026-12-02-v12-aligner-decision.md`) |
| **Mesure sur données réelles** | **Pilote + jeu annoté faits** | pilote 20 chapitres (3 chaînes), jeu annoté zh→fr (39 dev / 61 test), Stage 1 : faits ; restent : relecture humaine du jeu ; témoin de
           contamination disponible et sondé le 02/12 (`wwitness`, 5 sondes, reconstruction 0 %, chute +0,10) |

**Constat directeur** : le code livré a dépassé la mesure. Le plan qualité posait « le lot B
rend la qualité mesurable, à livrer avant d'ajuster les prompts » ; or la calibration (`B-8`)
dépend d'un jeu annoté qui n'existe pas, et l'état « 0 » des ablations n'est récupérable que par
git. La feuille de route (§5) remet donc **la mesure avant la suite**.

### 0.1 Durcissements livrés (01/12/2026)

- `qa_results.checks` : encodage canonique unique (décodeur partagé `db/qa_payload.py`, écriture
  JSON native) - plus de double encodage.
- Constantes de routage QA dans `Settings` : poids MQM 25/5/1/0, échec 10,0, confiance 0,6,
  mineur 3.
- Garde de dérive de modèle aux frontières d'étape (`ModelDriftGuard`) : `warning` seul,
  `jobs.result.model_drift`, dédoublonnage, fail-open.
- CLI `probe` (dix sondes) et rapports JSON uniformes `artifacts/probes/<work>/<date>.json`
  (V-10a).
- Goldens de typographie par profil (`fr`, `en`, `other`).
- Inventaire des chemins de configuration aligné (`deployment.md`, `implementation-plan.md`,
  `plan-ingestion-txt.md`).

### 0.2 Lots fusionnes a `537771a` (02/12/2026)

- **V-9 (instrument)** : sonde `judge_length_bias` (nom canonique a underscore), transport stub
  deterministe `biased` / `neutral`, sous-commande `probe judge-length-bias` (`--stub`,
  `--threshold`, `--max-items`). La mesure sur LLM reel reste une campagne separee (H8).
- **V-13 (corpus latin)** : fixture `tests/fixtures/v13-latin-copy-corpus.jsonl` (copie
  0/25/50/100 %), test que la copie de source detecte 100 % et passe 0 %, correctif du banc
  (`target_script` faux negatif compte seulement si le script source sort des familles du script
  cible) et detail additif `copy_similarity`. Decision de promotion en attente de mesure.
- **Garde budget** : reglage opt-in `budget_token_cap` (`int | null`, desactive par defaut,
  ordre 11), `BudgetExceeded` non retryable nommant le plafond, avertissement unique par run
  quand `budget_usd` est arme mais qu'un role utilise un modele sans cout catalogue.
- **Voisinage de reparation** : les cles de tentative repair / seconde chance / `scene_risk`
  incluent une empreinte stable des traductions voisines rendues (hashes seulement, jamais le
  texte brut) ; `scene_risk` utilise un instantane avant mutation. Re-key assume des tentatives
  existantes, documente ci-dessous (invariant 6).
- **PostgreSQL** : verification deja consignee par le lot docs precedent (suite PG 1815/0,
  migrations 0001->0029, restauration) ; non dupliquee ici.

### 0.3 Lots fusionnes a `16f5b11` (02/12/2026)

- **Sauvegarde systemd** : `deploy/factory-backup.service` + `deploy/factory-backup.timer`,
  execution quotidienne a 03:17 UTC, `EnvironmentFile=/etc/factory/backup.env`,
  `User=factory`, destination `0700`, installation documentee dans `deploy/README.md`.
  Unites livrees, non installees sur un hote.
- **Garde budget (borne)** : deduplication de l'avertissement des modeles sans cout catalogue
  bornee a 1024 runs recents (FIFO) ; comportement fonctionnel inchange.

### 0.4 Lots fusionnes a `669d7dc` (03/12/2026)

Etat de reference : HEAD `669d7dc` (merge de `eval/judge-second-rater-kimi` dans
`litellm`), image deployee `translation-factory:litellm-669d7dc` (id `63bc2ba89de1`).
Verification : suite complete **2055 passes, 2 skips** ; `ruff` et `mypy` propres
(**181 fichiers**) ; webui `npm test` **12 fichiers / 54 tests** et `npm run build` OK.
Aucun de ces lots ne modifie `RATIO_BOUNDS` (les bornes de paire restent
inchangees), la grille du juge, les prompts ni les invariants ; J9/R1 restent ouverts.

- **Corpus candidats** : XLSum et `laion/Project-Gutenberg` consignes comme points de
  depart possibles (section 7, annexe A), sans adoption ni mesure.
- **Ratio a trois niveaux** (`check_ratio`) : `RATIO_BOUNDS` **inchange** ; paires non
  calibrees en defauts generiques de famille de scripts (`default`, `warning`), jamais
  bloquantes ; bornes en ligne `median*0.4..median*3.0` a partir de
  `RATIO_ONLINE_MIN_SAMPLES = 30` segments mesures, elargies aux bornes de famille ;
  `ja->fr` sans cas special et non bloquant ; provenance `state`/`samples`/`median`/
  `bounds`/`source_family` (aucun texte brut).
- **Payloads LLM de debug** : `llm_debug_payloads` desactive par defaut, migration
  **0031** (cinq colonnes `llm_calls`), capture au transport commun, assainissement,
  cap 1 MiB.
- **HUD live et request viewer** : `/api/live` (compteurs LLM et jobs, listes plafonnees
  a 50), detail lecture seule `GET /api/live/llm/{call_id}`.
- **Operations Analytics** : page et `GET /api/analytics` lecture seule (volumes tout
  temps, fenetre `days`, `work_id` optionnel, agregats SQL, aucun LLM ni migration).
- **ETA de job** et **detail de progression d'etape** (`overall`/`task`, audit monotone,
  `qa`).
- **Politique de traduction des noms par oeuvre (D-N10)** : migration **0032**,
  categories et valeurs `auto`/`translate`/`keep`/`meaningful`, heritage de serie copie
  seulement si l'enfant est `NULL`/`auto`.
- **Garde dernier admin**, **avertissement de prerequis d'etape** (conseil seul,
  `btn.rerun_current`), **UI vocabulaire/relations** (retour a la ligne ENTITY/TYPE/
  DECISION, type de relation toujours visible), **concurrence F1/F2/F4** (coutures
  sequencees, `window_limits` non mute, progression monotone) et **patches SQLite dev
  0031/0032** idempotents.
- **Restent ouverts** (aucun n'est clos par ces lots) : panel juge / J9 / relecture
  humaine (adjudication obligatoire), second annotateur et kappa inter-annotateurs,
  corpus `ja->fr` optionnel et non bloquant, installation des unites systemd,
  J10/J11/J12 non-MVP gates, R1 **NOT APPLICABLE**
  (attestation de coherence post-migration `0004`, voir section 5 ; voir la note de
  reconciliation du libelle `J9/R1` dans `docs/CHECKLIST.md` section 10). Le nettoyage
  des repertoires orphelins `.kilo/worktrees` a ete fait le 08/12, et le corpus serie est
  complet (20 chapitres) a la meme date (`docs/CHECKLIST.md` §21).

---

## 1. Principes

1. **Une hypothèse n'est tranchée que par des données** (§6) ; « à mesurer » n'est jamais
   remplacé par une intuition. Une sonde sans données rend `skipped`, jamais `ok`.
2. **Les seuils suivent la doctrine §2.1** (pré-enregistrés, calibrés sur un jeu dev, évalués sur
   un jeu test, versionnés).
3. **Un contrôle ne fait réécrire du texte que s'il est objectif ou calibré** (§2.2).
4. **Toute dégradation silencieuse devient visible** dans le bilan du job (D-Q9, invariant 9).
5. **La re-traduction est une décision d'opérateur** : un changement de rendu ou de hash marque
   `stale` avec `impact_preview` exact, ne re-traduit jamais automatiquement (§2.3).
6. **Pas de lot optimisé à l'aveugle** : chaque lot est suivi d'une ablation (§7) ou, à défaut,
   déclaré « non mesuré » dans la CHECKLIST.

---

## 2. Doctrines transverses (résolutions de l'audit du 27/10)

### 2.1 Seuils : pré-enregistrement, dev/test, versionnement  *(R-2, R-7)*

L'ancien énoncé « seuils non révisables après mesure » contredisait la calibration `B-8`. Règle
unique :

- **Valeurs de départ pré-enregistrées** (tableau §6.3) : fixées *avant* toute mesure, datées.
  Elles s'appliquent tant qu'aucune calibration n'a été validée.
- **Calibration** sur un jeu annoté **dev**. **Évaluation** de la valeur retenue sur un jeu
  **test disjoint**. Jamais d'ajustement sur le jeu de test. Un seuil ne peut être « révisé après
  mesure » que par cette voie, jamais en regardant les résultats d'une ablation.
- **Tailles** : plancher diagnostic = `MIN_ANNOTATED = 30` par paire (kappa, lecture
  qualitative) ; **calibration = 30 dev + 30 test minimum par paire** (objectif 200). Avec moins,
  on n'ajuste pas : on rapporte.
- **Versionnement** : un `ThresholdSet` (identifiant, date de fixation, empreinte) regroupe poids
  MQM, `MQM_FAIL_THRESHOLD`, seuil de confiance, seuils `generic_*`, `second_chance_min_gain`,
  seuils de sondes. Son identifiant est **horodaté sur chaque `qa_results`** (colonne nullable, à
  côté de `score_version`) ; **changer un seuil change la clé de comparaison** — jamais de delta
  entre deux jeux. **Posé en J2 (29/10/2026)** : `qa/thresholds.py` construit le jeu depuis ses
  sources uniques (constantes `qa/routing.py` + `Settings`, date de fixation
  `Settings.thresholds_fixed_at`, pré-enregistrée au 27/10/2026) ; l'identifiant
  `ts-AAAA-MM-JJ-<empreinte>` estampille `qa_results.threshold_set` (migration `0022`).
- **Une seule maison** : aujourd'hui trois régimes coexistent (constantes de `qa/routing.py`
  reportées à la main, réglages `Settings` en base éditables par l'admin, exigence « `Settings` avec
  date »). Cible : les valeurs vivent dans `Settings` (schéma typé, libellés), l'`ThresholdSet`
  en est l'instantané publié ; `routing.py` lit ce jeu. État J2 : l'instantané lit déjà chaque
  valeur à sa source unique (l'empreinte ne peut pas diverger des valeurs exécutées) ; les
  constantes de routage sont migrées dans `Settings` (01/12) ; reste l'écriture des jeux datés par
  `B-8` (calibration).

### 2.2 Graduation des contrôles déterministes  *(R-3)*

Un contrôle déclenche une **réparation** (`blocking`) seulement s'il est :
- **objectif** — son verdict ne dépend d'aucun seuil réglable ni d'aucun modèle (alignement,
  balisage, résidu de script source, encodage/mojibake, script de sortie majoritairement faux) ; ou
- **calibré** — sa sonde (§6) a produit un verdict avec données et dans le seuil.

Tout contrôle **heuristique à seuil non calibré** démarre `warning` (donnée de comparaison,
invariant 5) : `ratio`, `omission`, `loops`, `tu_vous`, `meta_text`, `balanced_delimiters`,
`ngram_repetition`, et — **requalifiés en `warning` le 29/10/2026 jusqu'à `V-13`** —
`copy_of_source` (similarité à 90 %) et `target_language_id` (lingua) : leur taux de faux
positifs n'était mesuré par aucune sonde. Depuis, `copy_of_source` a été promu `blocking` le
30/10 apres un verdict `V-13` `ok` sur 20 chapitres zh<->en (0 FP / 0 FN) ; `target_script`
reste `blocking` et `target_language_id` a été promu `blocking` **conditionnellement** le
08/12 (`7638ed4`) : il ne bloque que lorsqu'il est actif (`generic_lingua_enabled=true`,
`lingua` installé, langue supportée), reste `warning` inerte sinon, et est désactivé par
défaut. Mesure combinée : `target_script` 0 FP sur 1010 négatifs et 0 FN sur 934 positifs
fabriqués ; `target_language_id` 1 FP sur 1010 négatifs et 0 FN sur 935 positifs fabriqués
(`2cb05c8`, `docs/decisions/2026-12-08-target-language-id-blocking.md`). Les
controles historiques zh->fr (`numbers`, `names`, `cjk_residual`, `dialogue_punctuation`)
restent `blocking` par non-régression. Promotion d'un contrôle `warning` → `blocking` :
verdict de sonde `ok` sur données réelles, consigné dans la CHECKLIST. Depuis le 02/12, le
corpus latin->latin de V-13 est ferme (copie 0/25/50/100 %, detection 100 % et 0 % sans
alerte).

### 2.3 Versions de rendu et invalidation  *(R-1, R-6)*

- `CONTEXT_RENDER_VERSION` est à **7** (campagnes 1 et 2 cumulées, puis convention horaire du
  06/12 : bloc de format toujours injecté au traducteur, sans `scene_prefix` ni juge). La valeur
  4 correspondait à la
  campagne 1 : hash alias/noyau/résumés, anti-spoiler, type de segment,
  typos ; **J5** : fiche de faits bornée + facettes `statut`/`camp`, guide de style à libellés
  neutres ; la valeur 6 ajoutait le préfixe-scène voix/temps (F-4). Le texte « une seule montée »
  est abandonné : les lots C (genre, matrice
  dirigée),
  D (rendu neutre, budget de préfixe, état de fin d'arc) et F (étiquette « source non traduite »)
  **changent le rendu** et ont monté la version. Doctrine : **les montées sont cumulatives et
  annoncées ; la re-traduction est groupée par l'opérateur** à la fin d'une campagne de lots
  (campagne 1 = J5+J6, campagne 2 = J7). Tant qu'aucun corpus n'est traduit à l'échelle, une
  montée ne coûte rien.
- **Édition d'un prompt de `prompts/v5/`** : l'empreinte de contenu (`prompt_fingerprint`) entre
  dans les clés d'appel **et** de ligne de chaque étape à prompt fichier ; une relance re-joue
  exactement l'étape concernée (invariant 6). Les traductions déjà publiées ne sont **pas**
  marquées `stale` (le `context_hash` reste l'ancrage de fraîcheur : source, bible, fenêtre,
  modèle) ; la re-traduction relève de la procédure « invalidation volontaire ». L'écran de
  relecture doit signaler « produit par une version antérieure du prompt » (à instruire en J4).
  `rapport.md` (acquis 6) est aligné sur cette sémantique.
- Une **nouvelle étiquette de version** (`v6`…) reste la voie d'une invalidation volontairement
  large. Les prompts en code (revue, style, résumés) restent versionnés par `prompt_version`.
- Toute montée est précédée d'un `impact_preview` exact (même mécanisme que `bible/edit.py`).

### 2.4 Dépendances d'ordre

- Les **changements de schéma d'extraction** (C-1, D-2, D-4, D-6) forcent un rejeu de la pré-passe
  (coût élevé) : ils sont **groupés en un seul jalon** (J5, « pré-passe v2 »).
- Les **tests de classe P précèdent** les lots qu'ils guident ; les **sondes sont versionnées avec
  le code qu'elles mesurent** (la sonde `variant_cap` change avec D-3, `hard_window_rate` avec
  F-9).
- Aucune donnée de juge n'est produite à l'échelle avant `V-8a` (les votes par passe ne sont pas
  persistés aujourd'hui : irrécupérables après coup).

### 2.5 Écarts connus assumés

- **Dérive stylistique et tu/vous localisés** : la boucle audit → re-traduction est fermée
  (G-1, 06/11) pour les écarts `blocking` portés par un segment ; la dérive stylistique
  (G-2, 06/11), le tu/vous à date et par segment (G-3, 06/11) et la sélection stricte
  `blocking`/`warning` (G-4, 06/11 : point unique de gravité, type inconnu = `warning`) sont
  livrés. J8 est terminé.
- **Auto-préférence** : juge, confirmation et seconde chance restent d'une autre famille que le
  traducteur ; garde-fou porté par l'admin (D-M9), jamais vérifié par le code.
- La **confirmation `B-4` est faite par le même modèle** que celui qui a signalé le défaut, avec
  « doute sincère → confirme » : sa précision est une hypothèse à mesurer (H15, `B-8`).

---

## 3. Registre des constats de l'audit (état)

Audit de l'ensemble du pipeline hors nommage (quatre volets, constats clés revérifiés dans le
code). Légende : ✔ livré · ◐ partiel · ○ à faire.

### 3.1 Défauts majeurs

| # | Défaut | Lot | État |
|---|---|---|---|
| Q1 | Aucun genre grammatical / pronom / honorifique dans extraction, bible, rendu, hash | C | ✔ (C-1..C-6, J5/J6 : genre, pronoms, honorifiques, rendu et hash) |
| Q2 | Audit de cohérence en lecture seule : rien ne re-traduit (invariant 8 non bouclé) | G-1 | ✔ (06/11 : boucle bornée, invalidation ciblée, rondes persistées) |
| Q3 | Prompt du juge quasi inexistant, score ad hoc | B-1, B-2 | ✔ (calibration `B-8` ○) |
| Q4 | Verdict porté par le chapitre entier | B-3 | ✔ |
| Q5 | Défaut critique vu par une minorité de passes supprimé | B-4 | ✔ |
| Q6 | Aucune detection de source copiee / langue de sortie | B-5 | ✔ (V-13 : corpus zh<->en et latin fermes ; promotion `target_language_id` en attente de mesure) |
| Q7 | Sortie tronquée sans repli ; alignement non validé | A-3, F-7 | ✔ (A-3 ✔ ; F-7 ✔ 04/11) |
| Q8 | Typographie : seul `fr`, dépendante de la sortie du modèle | E-1, E-2 | ✔ (E-1/E-2 : typographie déterministe par profil ; goldens fr/en/other 01/12) |
| Q9 | `context_hash` ne couvre pas les alias | A-1 | ✔ |
| Q10 | Anti-spoiler incomplet | D-1, D-4 | ✔ (D-4 + D-1 : lien `alias_of` daté consommé dans le rendu et l'index, J6) |

Fonctionnement : `core_limit` câblé (A-2 ✔) · couture du dernier lot (A-4 ✔) · titres de
chapitre/œuvre jamais traduits (E-4 ✔).

### 3.2 Traduction

| # | Constat | Lot | État |
|---|---|---|---|
| T1 | Prompts `translate*.md` minces (dialogues, onomatopées, idiomes, poésie, titres…) | F-1 | ✔ (05/11 : blocs de règles par profil) |
| T2 | Aucune consigne sur le bloc « analyse de scène » | F-2 | ✔ (05/11 soir : consignes `intent` + politesse par locuteur) |
| T3 | Type de segment absent de la fenêtre | F-3 | ✔ |
| T4 | L'analyste ne reçoit pas le guide de style | F-4 | ✔ (05/11 soir : extrait voix/temps dans le préfixe-scène) |
| T5 | Réparation appauvrie (ni style, scène, continuité, voisinage) | F-5 | ✔ (06/11 : scène + voisinage ±2 + but reformulate) |
| T6 | Défaut sans `segment_ids` → réparation de la fenêtre entière | F-6 | ✔ (06/11 : locus probables ou warning) |
| T7 | Continuité en début d'arc : verbatim = texte source non étiqueté | F-8 | ✔ (06/11 : omission au premier passage) |
| T8 | Seconde chance : statut publie, marge, `reasoning_effort` | A-6 | OK (marge mesuree 02/12 : 0,05 non atteint sur 23 fenetres ; gain brut +0,0097, IC95 -0,0113..+0,0292) |
| T9 | `is_hard_window` : un segment escalade tout le chapitre ; heuristiques POEM/SYSTEM propres au zh | F-9 | ✔ (06/11 : escalade proportionnelle `hard_window_steps`, `HARD_WINDOW_SHARE` = 0,2 ; typage poésie porté par `SegmentRules`, cf. CHECKLIST F-9 volets 1 et 3) |
| T10 | Hardcodés zh→fr en chemin générique (tu/vous, politesse, `chengyu`) | F-10 | ✔ (06/11 ; typos A-7 ✔) |
| T11 | Température 0,2 en dur | F-9 | ✔ (06/11 : `RoleConfig.temperature` + `llm_roles.temperature`, migration `0027`, défauts `translator`/`second_chance_translator` = 0,2, cf. CHECKLIST F-9 volet 4) |

### 3.3 QA

| # | Constat | Lot | État |
|---|---|---|---|
| A1 | Prompt du juge sans définitions/exemples/barème | B-1 | ✔ |
| A2 | Score non MQM, sans normalisation | B-2 | ✔ |
| A3 | Verdict par fenêtre | B-3 | ✔ |
| A4 | Agrégation avec sévérité dans la clé, pas de plancher critical | B-4 | ✔ |
| A5 | Copie de source / langue de sortie ; amorce « résidus » en 12ᵉ passe | B-5, B-4 | ✔ |
| A6 | Contrôles s'arrêtent au premier défaut | B-6 | ✔ (29/10 : collecte exhaustive par contrôle) |
| A7 | `check_ratio` borné par la paire (`RATIO_BOUNDS`) uniquement | B-9 | ✔ (30/10 : bornes par famille de scripts + borne robuste par médiane ; **03/12 politique à trois niveaux** : (1) paire calibrée (`RATIO_BOUNDS` présent) : bornes par type, état `pair` ; (2) paire non calibrée : défauts génériques de la **famille de scripts du source** (`LanguageProfile.ratio_bounds`), état `default` explicitement non calibré, `warning` seulement, aucun corpus de paire exigé ; (3) au-delà de `RATIO_ONLINE_MIN_SAMPLES` = 30 segments **mesurés** (plancher de longueur source), bornes **en ligne** `median*0.4..median*3.0` élargies aux bornes de famille, état `online` avec provenance (`samples`, `median`, `bounds`, `source_family`). `ja->fr` est une paire non calibrée, jamais un blocage fonctionnel. Mesures historiques conservées : zh->fr 0/990 et 1/143 (0,7 %), re-mesuré 0/20 FP zh->en) |
| A8 | `check_numbers` : `\d+` ASCII, sous-chaîne | B-9 | ✔ (30/10 : frontières `(?<!\d)…(?!\d)`, séparateurs de groupement par profil, numéraux chinois structurés via `chinese_to_int` (unité 十/百/千/万, stoplist lexicalisée), table « en lettres » + composition (« trois cents » = 3×100) fr/en, romains canoniques en cible) |
| A9 | `check_dialogue_punctuation` : seulement `"` / `«` | B-9 (dépend E-1) | ✔ (30/10 : `TypographyProfile.dialogue_quotes` de la **cible** — `fr` « " ” », `none` couverture historique ; cible sans profil = inerte ; autres langues avec E-1) |
| A10 | `check_tu_vous` : fenêtre entière, `ton`, règles sans date | B-9 | ✔ |
| A11 | Le juge ne reçoit ni arc, ni continuité, ni scène | B-7 | ✔ (29/10 : arc, continuité, scène compacte en tête des messages, par lot ; `JUDGE_MESSAGE_VERSION = 2` dans `judge_key` ; `prompts/v5/judge.md` contient déjà sa ligne « Entrée » : guide, résumés, arc, entités) |
| A12 | Routage non gradué ; confiance 0,6 non calibrée | B-6, B-8 | ✔ (gradation + re-juge B-6 ✔ ; calibration B-8 livrée 30/10 : balayage des 4 décideurs dev/test, seuil de confiance 0,75 dev / κ test 0,302, **garde de capacité refuse le juge actuel pour zh→fr** (κ < 0,6) ; application manuelle des valeurs en attente — règle opérationnelle inchangée) |
| A13 | Contrôles absents (délimiteurs, méta-texte, mojibake, n-grammes) | B-5 | ✔ |

### 3.4 Pré-passe, bible, contexte

| # | Constat | Lot | État |
|---|---|---|---|
| P1 | Aucun genre/pronom/honorifique/auto-désignation | C | ✔ *(04/11 données C-1/C-2, 05/11 rendu C-3/C-4/C-5/C-6)* |
| P2 | Index d'alias = sous-chaîne brute ; `_compact` retire espaces et apostrophes | D-2 | ✔ *(04/11 : frontières de mots par script, `_compact` latin conservateur)* |
| P3 | Pas d'enrichissement continu (invariant 2) | D-9 | ✔ (05/11 : delta d'entités entre lots d'arcs) |
| P4 | Anti-spoiler : alias/décisions/entités | D-1, D-4 | ✔ *(04/11 D-4, 05/11 : lien `alias_of` consommé à sa date)* |
| P5 | Plafond de 100 fusions silencieux | D-3 (bilan A-8 ✔) | ✔ *(04/11 : lots à couverture totale, reliquat compté)* |
| P6 | Fusions/types validés sans contexte | D-3 | ✔ *(04/11 : extraits `segment_id` + relations/faits dans les messages)* |
| P7 | Homonymes et titres évolutifs fusionnent | D-4 | ✔ *(04/11 : `disambiguator` + validation `split`)* |
| P8 | Fiches à date sans plafond ni contradiction | D-5 | ✔ *(04/11 : plafond + fold + `supersedes`)* |
| P9 | Matrice d'appel symétrique ; seul tu/vous | C-3 | ✔ *(05/11 : dirigée `A → B`, niveau `familier/neutre/respectueux/honorifique`)* |
| P10 | Guide de style orienté zh, sans extraits source | D-6 | ✔ *(04/11 : rendu neutre, extraits stratifiés, `address_and_names`)* |
| P11 | Résumés : plafonds, troncature par la fin, pas d'état de fin d'arc | D-7 | ✔ *(05/11 : troncature par la tête, état de fin d'arc dérivé, plafond proportionnel, repli mesuré)* |
| P12 | `core_limit` inopérant ; noyau mal ordonné ; pas de budget de préfixe | A-2 ✔, D-8 | ✔ *(05/11 : critère composite + rôle protagoniste, budget de préfixe à dégradation visible)* |
| P13 | Hygiène extraction (`extract.md` « v3 », docstring, `zh`) | A-7 | ✔ |

### 3.5 Aval

| # | Constat | Lot | État |
|---|---|---|---|
| V1 | Audit en lecture seule | G-1 | ✔ (06/11 : audit fermé, re-traduction ciblée bornée) |
| V2 | Pas d'audit de style/ton/continuité/dérive | G-2 | ✔ (06/11 : stylométrie déterministe + audit LLM échantillonné aux frontières d'arcs) |
| V3 | Titres jamais traduits ; libellés d'export en français | E-4 | ✔ (segments `title` traduits ; libellés d'export par profil) |
| V4 | Couture Temporal sautée pour le dernier lot | A-4 | ✔ |
| V5 | `context_hash` : alias, textes de résumés ; `_prev_summary` dupliqué | A-1 | ✔ |
| V6 | Typographie : dispatch en dur, pas de normalisation avant `: ; ! ?` | E-1/E-2 | ✔ (E-1/E-2 : `export/typography.py` par profil, normalisation avant `: ; ! ?`, goldens fr/en/other, cf. CHECKLIST V-2 et §15) |
| V7 | Seconde chance : voir T8 | A-6 | ✔ |
| V8 | Budget : coutures non comptées ; `BudgetExceeded` retentée | A-5 | ✔ |
| V9 | Notes d'auteur non persistées | E-5 | ✔ (04/11 : table + webui + export « section Notes ») |
| V10 | Profils absents (`ko`, `ru`, `de`, `es`, `it`, `pt` vers `other`) | E-6 | ✔ (04/11 : profils déclaratifs) |
| V11 | EPUB : TOC plate, JSONL pauvre ; tie-break `(attempt, id)` | E-7 (tie-break A-7 ✔) | ✔ (08/12 : TOC hiérarchique, ancres stables, JSONL `export-jsonl/v1`, EPUB octet-stable — `2f7b614`, `docs/export-format.md`) |
| V12 | **Crédits de traducteur/éditeur ingérés comme récit** (mesuré 20/20 chapitres sur `example/`) | E-5b | ✔ **04/11** (règle `en`/`fr` + repli structurel, trace `chapter_author_notes`, V-14) |
| V13 | Aucun aligneur inter-versions | V-11 ✔ ; V-12 tranche 02/12 (aligneur adopte pour l'evaluation) | ◐ (08/12 : sonde `alignment-coverage` en lecture seule livrée — `ee0e409` ; câblage pipeline bloqué par décision produit, `docs/decisions/2026-12-08-v13-aligner-production.md`) |

---

## 4. Décisions acquises (font foi)

### 4.1 Qualité (D-Q1…D-Q10)

- **D-Q1** Genre grammatical et marqueurs de personne (pronom, honorifique, auto-désignation) =
  données **structurées, versionnées et hachées** de la bible, extraites par la pré-passe,
  injectées dans la ligne d'entité, contrôlées par la QA quand la cible a du genre ; pilotés par
  drapeaux de profil (`has_grammatical_gender` cible, `gendered_source` source), jamais par paire.
- **D-Q2** Fermer la boucle d'audit : audit → segments en écart → re-traduction ciblée → ré-audit,
  **bornée** (`audit_max_rounds`, arrêt si les écarts ne baissent plus). Depuis G-1 (06/11), l'audit
  n'est plus en lecture seule : le service d'audit (`audit/closed_loop.py`) porte la correction
  ciblée, déclenchée par le stage local et par l'activité Temporal de fin de run ; les rondes sont
  persistées (`audit_findings`).
- **D-Q3** Le juge suit un **protocole MQM explicite** (prompt versionné, `quote`, échelle de
  confiance), un **score normalisé par volume source**, un **verdict par segment**, une
  **agrégation sans perte** pour `critical`/`major`.
- **D-Q4** La QA déterministe **gradue** (§2.2), **collecte tous** les segments fautifs et gagne
  des contrôles indépendants de la paire (copie de source, script/langue de sortie, méta-texte).
- **D-Q5** Typographie = **`TypographyProfile` déclaratif** (`fr` complété, autres profils en E),
  idempotence testée **par profil**. **Répartition explicite** (E-2) : une règle est portée soit
  par le post-traitement déterministe (fonction pure du texte), soit par le profil/la bible
  (convention d'œuvre), soit par le LLM (exige le sens) — ce dernier **jamais seul** : un contrôle
  déterministe le rend visible. Un comportement spécifié et testé n'est jamais requalifié en bug
  sans décision explicite.
- **D-Q6** Contexte **fidèle à la date** : alias, décisions, entités rendus à partir de leur
  chapitre ; `context_hash` couvre **tout ce que le prompt rend**.
- **D-Q7** Le **titre** (chapitre, œuvre) est un segment de type `title` : traduit, jugé, haché,
  exporté ; aucun libellé d'export codé en français.
- **D-Q8** Prompts de traduction/réparation/scène enrichis par blocs **paramétrés par profil** ;
  la réparation reçoit le **même contexte** que la traduction.
- **D-Q9** Toute dégradation silencieuse devient visible dans le bilan du job.
- **D-Q10** Aucune correction ne contourne un invariant.

### 4.2 Nommage des entités (D-N1…D-N11) — livré

- **D-N1** Une décision n'est écrite que si elle a été tranchée : le repli « identité » n'est
  jamais persisté ; sans règle déterministe l'entité est **non décidée** (`(non décidé)`).
- **D-N2** Trois niveaux : *mécanique* (translittération par profil source, forme indicative,
  jamais une décision), *éditorial* (rôle `namer`, par lots, contextuel), *contrôle* (relecture
  croisée + conseil, routage par risque).
- **D-N3** Le `namer` propose et justifie ; il ne détecte jamais les entités au runtime
  (Aho-Corasick) et ne voit que des IDs stables et des extraits référencés par ID de segment.
- **D-N4** Aucune table par paire dans le code : les principes vivent dans `prompts/v5/namer.md`
  paramétré par les langues ; les profils ne portent que la translittération mécanique.
- **D-N5** `keep` = **choix tracé** (stratégie, justification, confiance, auteur) ; la
  justification de repli n'est jamais présentée au relecteur (anti-acquiescement).
- **D-N6** Revue à **couverture complète** et routage par risque `needs_council` : désaccord avec
  forme proposée, `keep` non confirmé sur type commun {faction, technique, item, titre, lieu},
  confiance < `naming_confidence_threshold`, collision, incohérence d'entité composée (motif v).
- **D-N7** Entités composées détectées mécaniquement (`prepass/composition.py`, table d'alias,
  frontières du profil source), signalées, jamais réécrites automatiquement.
- **D-N8** Provenance complète ; `human` et `inherited` **jamais re-tranchés** ; migration
  `rename-entities` append-only avec aperçu d'impact et invalidation ciblée.
- **D-N9** Rôle `namer` **optionnel**, repli `analyst`. `prompts_version` = `v5`.
- **D-N10** Politique de traduction des noms, par œuvre et **avant la pré-passe** : trois
  catégories indépendantes (`characters`, `organizations`, `places`) valant `auto`
  (défaut, comportement historique), `translate`, `keep` (conservation explicite et
  tracée, D-N5) ou `meaningful` (traduire seulement si le nom porte un sens). Elle
  entre dans le contexte du `namer` (bloc explicite + valeur par entité) et dans sa
  clé d'idempotence, ainsi que dans le manifeste de pré-passe : un changement rejoue
  les entités **encore non décidées**, jamais les décisions persistées (invariant 2 ;
  le re-nommage explicite reste le seul chemin de révision). En série, la politique
  du parent est copiée si l'enfant n'a pas de choix local (`NULL`/`auto`), avec
  `translation_policy_origin`; un choix local n'est jamais écrasé. Invalidation :
  aucune retraduction immédiate n'est déclenchée par l'écriture de la politique —
  c'est la prochaine pré-passe qui décide, la bible et le contexte de traduction ne
  changeant qu'après de nouvelles décisions.
- **D-N11 (05/12/2026) — la translittération mécanique est un candidat, jamais une
  décision** : l'ablation du 02/12/2026 (17,3 % d'exactitude de traitement pour la
  mécanique seule contre 97,1 % avec le `namer`, §7 J1) montre que la décision
  éditoriale porte le gain. La pré-passe normale ne persiste donc plus aucune
  décision mécanique : pinyin/Hepburn produisent une liste **bornée de candidats**
  (forme par défaut en tête, variantes d'ordre et d'espacement), jamais une forme
  faisant autorité. Le `namer` tranche **toutes** les entités encore non décidées
  (une entité qu'il omet reste explicitement non décidée), y compris celles qui ont
  un candidat ; une translittération doit **réutiliser un
  candidat** (hors liste, elle est ramenée au candidat par défaut, compteur
  `transliteration_normalized` et log visibles). La **politique de noms par œuvre
  est contraignante** : `keep` est forcé déterministiquement (choix tracé, D-N5),
  `translate` est routé au conseil par la revue, `meaningful` est porté par le
  prompt du `namer` et `auto` ne contraint rien. Le seul chemin qui persiste encore
  une décision mécanique est le **repli dégradé visible** quand `prompts/{version}/namer.md`
  est absent (bilan de job explicite). Les décisions déjà persistées (humaines,
  héritées, lots précédents) ne sont **jamais re-tranchées** : un backfill des
  anciennes bibles exige `rename-entities` ou une nouvelle œuvre, aucun rejeu
  automatique. `confidence` est désormais renseignée pour les œuvres zh/ja après
  une pré-passe fraîche (le namer voit tout le périmètre), avec la **même
  sémantique** qu'avant : valeur déclarée par le namer, utilisée pour le routage
  par risque, non calibrée. La production implémente ainsi le comportement (c)+(d)
  de l'ablation, avec les contraintes de candidats et de politique en plus : le
  caveat « périmètre namer de production vide pour zh-s » est **fermé**.

### 4.3 Sémantique des livraisons du lot B (font foi)

- **B-2 (score)** : poids MQM critical 25 / major 5 / minor 1 / cosmetic 0 ; densité normalisée par
  volume source (mots en alphabétique, caractères en CJK via `LanguageProfile.is_cjk`) ;
  `score = 1 − min(1, densité / MQM_FAIL_THRESHOLD)` ; la `confidence` du juge est un **signal
  séparé**. `SCORE_VERSION = "mqm1-window"` ; migration `0021` (`qa_results.score_version`,
  nullable, `NULL` = historique). **Jamais de delta entre deux `score_version`** ; la relecture
  masque tout score d'un autre protocole.
- **B-3 (verdict par segment)** : `routing.segment_statuses`, trois règles — strict (aucune issue
  `major+`, aucun suspect déterministe, `minor` sous seuil), suspect non nommé, **doute non
  localisable** (verdict de fenêtre défavorable sans signal localisable → fenêtre entière
  flaggée) ; un signal localisé même `minor` n'affecte que son segment. `translations.status` est
  par segment ; `sync_chapter_status` inchangé ; la seconde chance cible les segments douteux
  (repli fenêtre sans signal) ; `is_better` : rang de verdict → nombre d'acceptés → score ;
  `SEGMENT_SCORE_VERSION = "mqm1-segment"` ; **statut épinglé** par segment
  (`published_statuses`) : un marquage humain rend le segment inéligible à la seconde chance.
  Les attestations de comptage par segment (2/1, 1/1, 2/2) sont la sémantique voulue.
- **B-4 (agrégation sans perte)** : clé de vote `(segment_id, category)` **sans sévérité** ;
  sévérité retenue = max des passes signalantes ; plancher : un `critical` vu par ≥ 1 passe
  (≥ 2 au-delà de 3 passes) survit à la minorité, marqué `needs_confirmation` ; `major`/`minor`/
  `cosmetic` à minorité tombent. **Marquage élargi** : une sévérité retenue `critical`/`major` dont
  les votes de niveau restent sous la majorité est aussi marquée, même sur une clé majoritaire.
  **Repli `fallback_severity`** (plus haute sévérité soutenue par une majorité cumulée de passes) :
  à l'infirmation le défaut se replie à ce niveau ; il n'est écarté que s'il ne survivait que par le
  plancher. **Passe de confirmation** (`prompts/v5/judge_confirm.md`, rôle `judge`,
  `ConfirmationResult`, doute → confirme) qui tranche **avant réparation** dans `judge_window`
  (tous flux). Clé `judge_confirm_key` = clé + `prompt_fingerprint` du prompt **effectif**.
  Amorces réordonnées (3 premières : exactitude+complétude, terminologie+noms, résidus+fluidité),
  **10 amorces**, `JUDGE_PASSES_MAX = 10` (défauts 3 / 10 renforcé). `QaIssue.needs_confirmation`
  et `fallback_severity` sont `SkipJsonSchema` : jamais dans le schéma envoyé au juge.
  **Troncature (D-J36, 05/12/2026)** : plus de division de lot par longueur ; un seul repli
  `thinking=False` (clé dérivée, provenance `without_thinking`), puis `JudgeUnavailableError`
  → `judge_result=None`, `score=None`, marque `{"unavailable": ...}` ; la division de schéma
  des lots divisibles reste. Détail : `docs/handover-judge.md` (D-J36).
- **B-5 (contrôles génériques, `qa/generic.py`, pur)** : `copy_of_source` (rapidfuzz `3.14.6`,
  NFKC lettres/chiffres, seuil 90, < 10 caractères non jugé, hors formes `keep` et `author_note`),
  `target_script` (`LanguageProfile.script`, majorité stricte), `target_language_id` (lingua
  optionnel, extra `lingua-language-detector==2.2.0` installé par `uv sync --extra lingua` ;
  jamais une dépendance dure : sans le paquet le contrôle reste inerte et signalé. Drapeau
  `generic_lingua_enabled` + seuil `generic_lingua_min_confidence` (défaut mesuré 0,5),
  détecteur construit une fois), `encoding`, `meta_text`, `balanced_delimiters` (**comparé à la
  source** : seules les ruptures introduites par la traduction), `ngram_repetition` (seuil échelonné par taille
  de motif + garde source). Graduation à revoir : §2.2.
- **§6.1 (empreinte de prompt)** : `prompt_fingerprint` dans les clés de chaque étape à prompt
  fichier ; `QaCategory` = 6 valeurs (parité épinglée avec `prompts/v5/judge.md`).
- **Seconde chance (A-6)** : compare le statut publié (`REPAIR` ramené à `FLAGGED`), marge
  `second_chance_min_gain` = 0,05, transmet `reasoning_effort`.
  **Mesure du 02/12/2026** (A/B apparie, 23 fenetres wpilot+wwitness, juge substitue
  `deepseek/deepseek-v4.1-flash-1017` `thinking:off`, `qwen/qwen3.8-flash` inutilisable) :
  gain MQM brut moyen **+0,0097** (IC95 -0,0113..+0,0292), 15 hausses / 8 baisses / 0 egalite,
  signe bilateral p=0,21 ; a 0,05 la porte selectionne **0/23** fenetre (gain realise 0).
  Quatre fenetres depassent +0,05 en score seul, mais trois retombent en verdict `repair`
  (rang inferieur a `flagged`) et une perd un segment accepte : sur cet echantillon l'ordre
  rang -> acceptes -> score decide avant la marge. 0,05 est conserve (pre-enregistre, aucune
  preuve de sur- ou sous-calibration) ; le blocage est le candidat seconde chance, pas le seuil.
  Le defaut `second_chance_enabled` reste **false** : aucune activation par defaut.

### 4.5 Décisions du 29/10 soir (opérateur)

- **D-B1 (garde budgétaire)** : `budget_usd` levé à 1000 sur l'environnement pilote — le coût
  réel du compte OpenRouter n'a pas d'importance pour les runs d'évaluation (décision
  opérateur, 29/10 soir).
- **D-P1 (`extract.md`)** : `prompts/v5/extract.md` corrigé **en place** — la ligne `register`
  listait les valeurs **en français** (`formel, familier, martial, surnaturel, humoristique`)
  alors que le schéma exige les littéraux anglais : le modèle copiait « surnaturel » et
  l'extraction échouait à la validation. Édition autorisée par l'opérateur (sous la garde de
  l'empreinte de contenu, §2.3). Correctif code associé : les replis de `complete_resilient`
  portent le **détail du rejet réel** (champ fautif, valeur refusée) — une correction générique
  (« JSON mal formé ») ne décrit pas un rejet de schéma et le modèle reproduit sa réponse.
- **D-P2 (proxy humain pour le jeu annoté J1)** : la colonne `human` de la feuille V-16 est
  remplie par **`anthropic/claude-sonnet-5.5`** (raisonnement low) — délégation opérateur ;
  autre famille que le traducteur pilote (xiaomi), garde D-M9 préservée. **Écart
  méthodologique assumé** : les étiquettes sont machine, `calibrate` mesure un accord
  inter-modèles ; une relecture humaine du jeu reste souhaitable avant tout résultat publié.
  Voie : `annotate-export` → `annotate-fill` → `annotate-merge` → `calibrate`.
  **Validé par l'opérateur le 29/10** : les annotations du proxy font foi pour le jeu
  zh→fr (39 dev + 61 test) ; κ mesuré = 0,169 (dev) / 0,357 (test).
- **E.17.4 bis (tests d'hypothèses minimales)** : tout score d'évaluation se calibre sur
  quatre hypothèses minimales — H1 `accuracy` (sens préservé, pas d'omission ni d'ajout),
  H2 `terminology` (conformité bible), H3 `fluency` (pas de répétition ni de syntaxe cassée),
  H4 `locale_convention` (ponctuation des dialogues) ; un test échoue dès qu'un défaut de sa
  catégorie est signalé en gravité **`major` ou pire** — **barre révisée par l'opérateur le
  29/10 (second tour)** : alignée sur la sémantique E.6 de `judge.md` (seul `major`/`critical`
  rend une sortie inacceptable ; `minor` est signalé mais non rejectant — la barre `minor+`
  initiale reste une **mesure comparative** « barre stricte » dans les rapports) ;
  `cosmetic` = négligeable au sens de `judge.md` ; **toute sortie qui échoue à un seul test
  est rejetée**. Les constantes de routage (`qa/routing.py`) ne bougent sans décision
  d'opérateur.
- **E.17.4 ter (seuils)** : les seuils d'acceptation vivent dans `prompts/v5/judge.md` ;
  toute évolution est une **décision d'opérateur** (jamais dans le code) et impose un
  re-calibrage.
- **E.17.4 quater (juge de référence)** : `anthropic/claude-sonnet-5.5` est la **seule
  référence publique** pour le score d'évaluation (rôle programmatique `annotator`,
  `output_mode="auto"` — Claude refuse le `tool_choice` forcé).

#### Décisions opérateur du 30/10 (juge, calibration, relecture)

- **D-J1 (nouveau juge)** : le rôle `judge` passe à `openai/gpt-6.1-sol` (remplace
  `deepseek/deepseek-v4.1-flash-1017`). Familles respectées : ≠ `xiaomi` (translator),
  ≠ `anthropic` (annotateur du jeu — l'accord reste inter-modèles, jamais auto-référent).
  La **garde de capacité** (κ ≥ `Settings.judge_kappa_min`) est la porte : la mesure
  sur jeu annoté décide de l'éligibilité du nouveau juge, comme elle a refusé l'ancien.
  **Mesure 30/10 (re-juge des deux œuvres, jeu reconstruit)** : κ dev **0,168** /
  κ test **0,127** — **la garde refuse aussi `gpt-6.1-sol`** (κ < 0,6) ; le balayage
  B-8 retient par ailleurs les valeurs opérationnelles (poids 25/5/1/0, échec 10,
  confiance 0,6) — rien à appliquer. Arbitrage opérateur ouvert : contrôle humain,
  autre modèle, ou re-calibration après relecture humaine du jeu (le κ est un accord
  **inter-modèles**, il mesure aussi les écarts de l'annotateur proxy).
- **D-J5 (garde de capacité, 30/10)** : `Settings.judge_kappa_min` **abaissé à 0,35**
  (était 0,6, pré-enregistré) — changement de protocole tracé, la valeur est
  **configurable et modifiable** par l'admin (`SETTING_SCHEMAS`, D-M26). L'option
  retenue qualifie `deepseek` (κ test 0,357) mais pas `gpt-6.1-sol` (0,127) : le rôle
  `judge` **revient à `deepseek/deepseek-v4.1-flash-1017`** (seul mesuré éligible) ;
  `gpt-6.1-sol` reste enregistré, sa mesure tracée. **Re-mesure du 30/10 (re-juge
  complet, messages B-7 + `judge.md` courants)** : κ dev **0,168** / test **0,127–0,149**
  — **deepseek est refusé lui aussi** sous l'état courant du pipeline. Décomposition
  : le **juge seul** (contrôles neutralisés) donne κ ≈ **0,00–0,02** — il accepte
  quasi tout (1 défaut majoritaire pour 100 segments quand l'humain en refuse 86) ;
  les contrôles (`ratio` warning 59/100, `names` bloquant 32/100) portent le peu
  d'accord (κ complet 0,15). Le 0,357 du matin datait de l'état antérieur
  (messages pré-B-7, contrôles pré-B-9) — non reproductible en l'état. La question
  ouverte est celle de la **sévérité du juge** (contexte B-7 dilue-t-il son
  attention ?) et de la **calibration des contrôles** (bornes zh→fr du ratio
  sous-calibrées : 4,4–6,2 observés vs 4,0 ; `names` bloquant sans sonde FP).
  **Diagnostic J2-bis (30/10, opérateur : « Diagnostiquer juge + contrôles »)** :
  sonde `probe.propose_ratio_bounds` — les bornes zh→fr signalaient **55,4 %** des
  1133 traductions publiées (dilatation réelle jusqu'à ~6,8×) ; re-calibrées par
  quantiles q01/q99 élargis 10 % (dialogue (0.9, 6.2) n=568, narration (1.58, 6.53)
  n=558 ; `poem`/`system` n insuffisant, inchangés). Sonde `probe_names` — FP
  **57 %** sur wpilot publié (13 % wwitness), rappel 99/89 % → `names` **regradué
  `warning`** (doctrine §2.2 : jamais de réécriture sans mesure). Sonde
  `probe_judge_severity` — le juge est **précis (1,0) mais très en retrait
  (rappel 0,15)** sur les 89 segments refusés par l'humain : la barre est dans
  `judge.md`/le modèle (E.17.4 ter, territoire opérateur). Effet mesuré après
  recalibration des contrôles : **κ test 0,127 → 0,203** (exactitude 0,39 → 0,69) ;
  garde 0,35 toujours franchie par le déficit de rappel du juge.
- **D-J6 (re-mesure de `gpt-6.1-sol`, 30/10)** : choix opérateur de le re-mesurer
  sous les contrôles recalibrés (son κ initial 0,127 était masqué par `names`
  bloquant + `ratio` à 55 % de FP). Verdict : **κ test 0,039** (exactitude 0,34) —
  **pire que `deepseek` (0,203)** sous le même état ; sa « sévérité » d'avant
  n'était que l'artefact des contrôles : ses défauts major tombent à côté
  (3 des 6 `repair` humains manqués, 18 refus humains acceptés). Le rôle `judge`
  reste sur `openai/gpt-6.1-sol` (décision opérateur) mais **aucun des deux juges
  mesurés n'est éligible** (garde 0,35) : le plafond de rappel est structurel,
  pas un choix de modèle parmi les deux. Reste : durcir `judge.md` (E.17.4 ter),
  tester `gemini-3-pro` en juge, ou contrôle humain assumé.
- **D-J7 (banc A/B traducteur, 30/10 soir)** : `google/gemini-3.1-pro-preview` vs
  `xiaomi/mimo-v2.6-pro` sur les 40 segments appariés de wwitness (route réelle,
  étiquetage proxy E.6 identique). **Résultat : le seuil E.6 sature** — refus
  publiée 90 % vs candidat 95 % (« tout minor → flagged » refuse quasi tout,
  quelque soit le traducteur). **Mais sur l'axe majeur, gemini est meilleur** :
  `repair` (majeur+) 8/40 → 5/40 (−37 %, 6 réparations évitées), acceptés 4 → 2.
  Conclusions : (a) le plafond de κ est le **seuil d'étiquetage**, pas le juge ni
  le traducteur — un jeu dont la barre refuse 90 %+ de tout ne peut jamais
  qualifier un rôle ; (b) la qualité majeure du traducteur pivot se mesure au
  `repair` (critères H1-H4 du Stage 1), pas au refus E.6. Suite : banc wpilot
  (+60 paires) pour la puissance, puis arbitrage opérateur sur la barre du jeu
  (recaler l'étiquetage au niveau majeur ?) et la bascule du pivot.
- **D-J8 (barre majeure du jeu annoté, 30/10 soir)** : opérateur — « recaler au
  niveau majeur ». La règle `human_decision_major` (≥ 1 `critical`/`major` →
  `repair`, mineurs informatifs) remplace E.6 pour la mesure de capacité ; les
  mêmes issues proxy servent les deux barres (règle hors clé : re-derivation
  **gratuite**, appels rejoués du cache). Jeu majeur :
  `artifacts/annotations/major/` (82 acceptés / 18 repair — 18 % de majeurs,
  plus de saturation). Machine barre majeure = `_machine_major` (bloquant ou
  défaut `major+` → `repair`). **Mesure (`gpt-6.1-sol`)** : κ dev 0,049 /
  **κ test 0,323** (exactitude 0,82) — la garde 0,35 est frôlée à 0,03 ; rappel
  majeur du juge 4/12 (précision 0,57). Deux leviers : durcir la barre
  `judge.md` sur les majeurs (E.17.4 ter) ou ajuster la garde (0,30
  qualifierait) — arbitrage opérateur.
- **D-J9 (durcissement de `judge.md` sur les majeurs, 30/10 soir)** : mandat
  opérateur — la consigne `major` exige la **recherche active** des défauts
  majeurs (idiomes au sens, omissions/ajouts, relations, temporalité) et tout
  défaut de ce niveau est toujours signalé ; la section Verdict clarifie que
  `issues` vide n'est fréquent que pour minor/cosmetic. **Effet mesuré** :
  κ dev 0,049 → **0,212** ; κ test **inchangé à 0,323** (matrice identique —
  le durcissement a déplacé des verdicts dev, pas test). La garde 0,35 reste
  frôlée à 0,027 : l'arbitrage du seuil revient à l'opérateur.
- **D-J10 (garde de capacité à 0,30, 30/10 soir)** : opérateur — `judge_kappa_min`
  abaissé à **0,30** (D-J5 l'avait portée à 0,35) : la barre majeure (D-J8)
  mesure κ test à **0,323** — le seuil qualifie le rôle `judge` sur la mesure
  honnête. Toujours configurable/modifiable (admin, `SETTING_SCHEMAS`) ;
  changement de protocole tracé.
- **D-J11 (bascule du pivot traducteur, 01/11)** : opérateur — `translator`
  passe de `xiaomi/mimo-v2.6-pro` à **`google/gemini-3.1-pro-preview`**
  (`pilot_setup` ROLES ; seul un changement de modèle réassigne un rôle).
  **Données (banc A/B apparié, 100 paires, proxy E.6 identique, route réelle)** :
  wwitness (ch. 1-3, 40 paires) 8 → 5 majeurs ; wpilot ch. 2/3/5 (17) 1 → 1
  identique ; wpilot ch. 1/4/6/9-20 (43) 9 → 5 — **combiné 18 → 11 (−39 %)**,
  11 améliorations / 4 dégradations (McNemar sur discordants, **p ≈ 0,12** —
  suggestif, sous le seuil usuel), 3 runs dans le même sens (2 gains, 1 nul) ;
  refus E.6 saturés des deux côtés (89 → 91) — l'axe mineur ne discrimine
  rien. **Arbitrage assumé** : direction des données vs coût/invalidation,
  pas une évidence statistique — le corpus pilote est le moment le moins cher
  pour basculer, l'invalidation croissant avec la taille du corpus.
  **Spec déployé = spec mesuré** : `thinking:on` (hérité de la base au banc),
  `max_token = None` (historique incident `max_token`) →
  `bk_…:google/gemini-3.1-pro-preview|thinking:on`. Divergence assumée :
  l'échelle d'escalade `('low', 'high')` (profil effort publié) remplace
  l'échelle vide du banc (mimo toggle) — les fenêtres difficiles escaladent
  désormais. **Conséquences** : (a) invalidation du corpus — spec dans le
  `context_hash` (invariant 6), 23 chapitres stale (wpilot 20 + wwitness 3),
  re-traduction au prochain passage du pipeline ; (b) tolérance d'alignement
  `[id|type]` ajoutée à `normalize_segment_id` (quirk observé chapitre 12 du
  banc : gemini annote la clé d'un suffixe `|type`) ; (c)
  `second_chance_translator` (z-ai/glm-5.3-flash) n'est plus « strictement
  plus fort » que le pivot — à requalifier avant toute ouverture du gate ;
  (d) `budget_usd` réaligné sur D-B1 (1000) dans `pilot_setup` — la base était
  retombée à 10 après le re-run de l'incident `max_token`. Familles D-M9
  respectées (judge openai ≠ translator google ; annotateur anthropic). Reste
  en marge : sorties tronquées sur fenêtres denses (F-7, J3), coût réel gemini
  à extrapoler au pilote.
- **D-J12 (re-bascule du pivot : glm-5.3-flash, 01/11)** : opérateur — gemini
  (D-J11) est **hors budget à l'usage** : 0,30 $ pour la seule traduction du
  chapitre 1 de `wwitness` (90 segments), soit ~0,003 $/segment hors QA.
  `translator` = **`z-ai/glm-5.3-flash`** (pivot flash, coût contenu) et
  `second_chance_translator` = **`deepseek/deepseek-v4.1-flash-1017`** (le
  pivot et la seconde chance ne peuvent partager une famille — garde D-M9 de
  `pilot_setup` ; deepseek ≠ z-ai ≠ openai). **Arbitrage coût assumé, sans
  mesure** : glm-5.3-flash n'a jamais été mesuré comme traducteur (l'A/B
  100 paires = gemini vs mimo) — D-J11 est tourné sur le budget, pas sur les
  données. Écart de doctrine tracé : « strictement plus fort que translator »
  (table des rôles, AGENTS.md) n'est pas établi pour deepseek flash vs glm
  flash — gate `second_chance_enabled` fermé, coût nul, **requalification
  exigée avant toute ouverture** (force ET pensée coupée du modèle).
  **Specs effectifs** : pivot `bk_…:z-ai/glm-5.3-flash|thinking:on` (l'effort
  `medium` prévu a été refusé à l'enregistrement — glm publie
  `low/high/max`), seconde chance `…:deepseek-v4.1-flash-1017|thinking:off|
  max_token:32768`. gemini reste enregistré **sans rôle** (modèle de mesure
  du banc A/B, reproducible). **Conséquences** : re-invalidation du corpus —
  les 172   segments gemini publiés (wpilot ch. 1-3, D-J11) sont repris en glm
  au prochain passage ; re-traduction complète du corpus mesuré dès
  rechargement de la clé OpenRouter (crédits épuisés 01/11).
- **D-J13 (juge basculé sur gemini-3.8-flash, 01/11)** : opérateur — la QA
  multi-passes est le **premier poste de coût** du pipeline (670 appels
  gpt-6.1-sol = 16,79 $ pour 2,5 chapitres de re-traduction, contre ~0 $
  pour la traduction glm flash) → `judge` = **`google/gemini-3.8-flash`**
  (`pilot_setup`, spec `bk_…:google/gemini-3.8-flash|thinking:on|
  max_token:16384`). Familles D-M9 préservées (google ≠ z-ai translator ≠
  deepseek second_chance ; annotateur anthropic). **Point de mesure à
  ne pas confondre** : la sortie `calibrate --bar major` du 01/11
  (κ dev 0,212 / κ test 0,323, « éligible ») **rejoue les votes `passes`
  stockés dans les feuilles** (calibrateur offline, aucun appel LLM) — ce
  sont les votes **gpt** (D-J6/D-J8) ; la κ de gemini-3.8-flash n'est
  **pas encore mesurée**. La qualification se fera sur le cycle complet :
  re-traduction (QA avec le nouveau juge → votes en base) → ré-export des
  feuilles (les jeux actuels lient les textes mimo/gemini — « ré-exporter
  la feuille » dès que la traduction publiée change) → `annotate-fill
  --rule major` (ré-annotation proxy) → `calibrate --bar major`. Jusque-là,
  l'éligibilité D-J10 (κ 0,323 ≥ 0,30) **ne porte plus sur le juge
  déployé**. Les seuils B-8 (`zh-fr.thresholds.json`, confiance 0,60…)
  calibrés sur les distributions gpt sont à re-vérifier sur les votes du
  nouveau juge.
- **D-J14 (juge basculé sur qwen3.8-omni-flash, 01/11)** : opérateur —
  gemini-3.8-flash (D-J13) consomme encore trop de crédits → `judge` =
  **`qwen/qwen3.8-omni-flash`** (flash bas coût, spec
  `bk_…:qwen/qwen3.8-omni-flash|thinking:on|max_token:16384` — profil
  raisonnement `budget_tokens`, sortie structurée vérifiée à
  l'enregistrement). **Contraintes vérifiées** : famille qwen ≠ z-ai
  (translator, invariant 5) ≠ deepseek (second_chance, D-M9) ≠ anthropic
  (annotateur — l'accord juge↔proxy reste inter-familles) ; partage de
  famille avec le `namer` sans règle contraire (seuls namer/reviewer/
  council doivent être distincts entre eux). gemini-3.8-flash reste
  enregistré sans rôle. La requalification κ (cycle complet, D-J13)
  s'applique au nouveau juge ; levier de coût restant si besoin :
  `thinking:off` sur le rôle (spec change, QA re-tirée).
- **D-J15 (budget de raisonnement borné sur le juge, 01/11)** : incident —
  `qwen3.8-omni-flash` en `thinking:on` **non borné** échoue en QA par deux
  modes corrélés à la longueur du raisonnement : (a) **troncature** — le
  raisonnement (12-14k tokens) mange le plafond `max_token:16384`, le JSON
  final est perdu (« aucun JSON exploitable », job 29) ; (b) **relâchement
  de schéma** — `issues` renvoyé sérialisé en chaîne au lieu d'une liste
  (`list_type`, job 30), sur les sorties les plus bavardes. Décision :
  `reasoning_budget = 4096` sur le modèle (API admin `upsert_model` — le
  budget entre dans le spec `budget:4096`, QA re-tirée, rien de qualifié à
  ce stade). Effets attendus : JSON complet sous le plafond, ~60 % de
  raisonnement en moins par appel (le raisonnement portait ~85 % des
  tokens). Si le relâchement de schéma persiste : transport
  `output_mode:json`, ou coercition `issues` (str → liste) dans le parsing
  du juge — à tracer alors.
  **Complément (01/11, même soirée)** : le `reasoning_budget:4096` s'est
  révélé une **borne douce** (raisonnement observé à 7-11k, max 14 227 —
  encore au bord du plafond de sortie) et n'a pas éliminé les deux modes
  d'échec. Décision révisée : **`thinking:off`** sur le modèle (kill-switch
  raisonnement, sonde D-M21 : 0 token) — spec
  `bk_…:qwen3.8-omni-flash|thinking:off|max_token:16384`. JSON court et
  complet, coût raisonnement nul ; qualité du juge sans pensée = non
  mesurée (comme l'était la version avec pensée) — tranchée par le cycle κ.
- **D-J16 (juge basculé sur mimo-v2.6-flash, 01/12 nuit)** : `qwen3.8-omni-flash`
  (D-J14) **écarté** — la sortie structurée n'est pas fiable à volume,
  quel que soit le réglage de pensée : `issues` sérialisé en chaîne (pensée
  on ou off), puis **listes stringifyées tronquées/malformées** (JSON
  invalide au char 975/1714, irrécupérable par coercition) — 4 jobs tués
  (29, 30, 33-36 hors récupération). Seul `issues` portait le défaut, le
  verdict par ailleurs correct. Décision : `judge` =
  **`xiaomi/mimo-v2.6-flash`** — le porteur du contrat « sortie structurée
  fiable avant tout » (extracteur, rôle le plus appelé de la stack, images
  de scène imbriquées à volume), `thinking:off` natif (zéro token de
  raisonnement — coût plancher), famille xiaomi ≠ z-ai (pivot) ≠ deepseek
  (seconde chance), partage de famille avec analyst/council sans règle
  contraire. Spec : `bk_…:xiaomi/mimo-v2.6-flash|thinking:off|
  max_token:16384`. La coercition `issues` str→liste (models/qa.py, D-J15)
  est **conservée** : tolérance de structure utile pour tout modèle.
  Alternatives documentées : `qwen/qwen3.8-flash` (même famille, `namer`
  prouvé) si un juge qwen est préféré. Requalification κ (D-J13, cycle
  complet) inchangée.
  **Complément (01/12 nuit)** : la division des lots sur erreur de schéma
  a été ajoutée au côté de celle de la troncature (`judge.py` — un lot
  dont le JSON dégrade est découpé comme un lot tronqué, singleton
  récalcitrant = levée). La cause du stringifyage a été identifiée dans le
  **transport** : les arguments d'un tool call ne sont pas contraints par
  grammaire (`tool_call` par défaut) — `issues` peut y être émis en
  chaîne. Le rôle juge est passé en **`output_mode: json_schema`**
  (`response_format` strict, décodage contraint : la forme liste est
  imposée par la grammaire) — spec
  `…|thinking:off|max_token:16384|output:json_schema`. Rappel : les
  troncatures observées venaient aussi des verdicts de 25 segments
  saturant `max_token:16384` — la division automatique les absorbe.
- **D-J17 (requalification κ du juge — 03/11, opérateur)** : le cycle
  complet (D-J13) est exécuté le 03/11 sur le **jeu apparié à D-J8**
  (mêmes 100 segments — wpilot 60 + wwitness 40, plis 39 dev / 61 test —
  refaits sur le corpus glm : feuilles neuves, labels proxy servis du cache
  d'idempotence, règle hors clé) ; votes de juge **uniformisés** par
  `rejudge` sur les 23 fenêtres (la paire QA est une par fenêtre, BF-10).
  `xiaomi/mimo-v2.6-flash|thinking:off|…|json_schema` : κ test **−0,084**
  (dev −0,040), rappel majeur **0/11**, précision 0/3 → **PAS éligible**
  pour la garde `judge_kappa_min` (0,30). Diagnostic : sous-déclaration
  de **sévérité** (14 majors émis sur 1133 segments ; 32 votes major en
  passes contre 653 minor ; ni alignement — 0 `segment_id` quirky — ni
  agrégation — 2 clés perdues sur 32 — en cause). Le `thinking:off` est
  porté par le **modèle** (partagé avec extractor/summarizer) : il ne
  peut pas être réactivé pour le seul juge. B-8 re-sweepé sur les
  nouvelles distributions (règle e6, fills en cache) : poids MQM
  `25/5/1/0` ré-affirmés, seuil d'échec 10, confiance 0,75 → 0,80 ;
  ECE 0,64-0,69 (H9 tient) ; H14/H15 sans signal (0 confirmation
  exercée). **Bascule `judge` = `qwen/qwen3.8-flash`** (candidat
  documenté D-J16, `namer` prouvé — décision opérateur) : la pensée du
  modèle (~15-22k tokens par verdict) mangeait `max_token:16384` entier
  (mode de panne D-J15, 13/15 appels tronqués en fumée) → **plafond du
  rôle porté à `32768`** (jamais au modèle — le `namer` partage
  qwen3.8-flash ; provisionné dans `pilot_setup` ROLES), transport
  `json_schema` conservé. Résultat : κ test **−0,011** (dev −0,040),
  rappel majeur **1/11**, précision 1/6 — le qwen émet des majors
  (3 major + 1 critical sur l'échantillon, contre 1 pour mimo) mais
  reste sous la barre. **Décision opérateur (03/11) : le juge reste
  `qwen/qwen3.8-flash`, explicitement noté « pas au niveau »** — la
  garde 0,30 n'est pas franchie, les verdicts du juge restent sous
  contrôle humain (le flag reste une donnée de comparaison, jamais une
  garantie) ; requalification à reprendre dès qu'un modèle plus fort est
  disponible (seul gpt-6.1-sol a été qualifié : κ 0,323, sur anciens
  textes — coût QA ~16,79 $ / 2,5 chapitres, ce que D-J13 chassait).
  Jeux annotés du 30/10 archivés dans `artifacts/annotations-archive-
  20261030/` (artefacts hors git) — les jeux liés aux textes publiés
  sont stales à chaque re-traduction (« ré-exporter la feuille »).
  **Statut (02/12/2026)** : juge historique, remplace par D-J18 ; qwen
  n'est plus le juge courant.
- **D-J18 (juge sur deepseek, 02/12/2026)** : operateur -
  `qwen/qwen3.8-flash` est **operationnellement inutilisable** (600-850 s de
  latence par appel, erreurs repetees pendant les campagnes du 02/12). Le role
  `judge` est fixe a **`deepseek/deepseek-v4.1-flash-1017`**, thinking coupe,
  sur le backend `bk_8257aa914bdc`. **Applique en base principale le
  02/12/2026 a 13:20** (sauvegarde prealable
  `archive/pilot-pre-judge-change-20261202.db`, juge qwen) ; la ligne du role
  porte `max_token:32768` et `output_mode:json_schema`. Spec effectif :
  `bk_8257aa914bdc:deepseek/deepseek-v4.1-flash-1017|thinking:off|max_token:32768|output:json_schema`.
  Verification : un appel de fumee via la passerelle du projet rend un JSON
  analysable en ~10,9 s pour 1,29e-05 USD. **D-M9** : le traducteur est
  `z-ai/glm-5.3-flash` ; deepseek appartient a une **autre famille**, le
  garde-fou inter-familles est donc satisfait (il reste porte par l'admin, pas
  par le code). **Consequence** : H8/V-9, la requalification kappa et les
  campagnes A/B de seconde chance se mesurent avec ce juge ; toute mesure
  anterieure prise avec `qwen/qwen3.8-flash` ou un autre juge doit **nommer son
  juge**. Le prompt `v5` et le transport `json_schema` sont inchanges.
- **D-J19 (requalification kappa sur juge de substitution, 02/12/2026)** :
  la requalification est faite avec le juge D-J18 (meme role que la base
  principale depuis le 02/12 13:20), 1 passe par lot, dans une **copie** de
  `pilot.db` (copie faite avant la bascule puis alignee sur le role deepseek).
  Jeu inchange de 100 segments apparies (wpilot 60 + wwitness 40 ;
  dev 39 / test 61), labels `anthropic/claude-sonnet-5.5` existants, sans
  re-annotation. **Decision operateur** : les labels du proxy sonnet-5.5 font
  foi comme reference humaine ; annotateur unique, donc **aucun kappa
  inter-annotateurs n'est calcule ni rapporte** (le kappa mesure l'accord juge
  vs reference proxy). 20 fenetres re-jugees (wpilot ch. 1-6, 9-18, 20 ;
  wwitness ch. 1-3) : 32 appels juge (31 ok, 1 troncature divisee), 20 paires
  QA ; latence juge mediane 3,9 s, p95 10,4 s, max 64,4 s (troncature) ; cout
  juge **0,0457 $** + analyste (scene) 0,1888 $ = **0,2345 $**, sous le
  plafond de 5 $. Mesure barre majeure (`calibrate --bar major --pair zh-fr`) :
  kappa dev **-0,066** (exactitude 0,872), kappa test **0,138** (exactitude
  0,754). Barre E.6 informative : kappa test **0,076** (exactitude 0,443), ECE
  **0,715** (seuil pre-enregistre 0,10, non calibre). **Garde de capacite :
  PAS eligible** (kappa test 0,138 < `judge_kappa_min` 0,30) ; les verdicts
  restent sous controle humain. Artefacts regeneres par `annotate-merge` dans
  `artifacts/annotations/` et `artifacts/annotations/major/` ; jeu date E.6
  dans `zh-fr.thresholds.json`. Aucun seuil n'est applique.
- **D-J20 (requalification kappa avec un juge plus fort, 02/12/2026)** : la
  requalification est faite avec `google/gemini-3.1-pro-preview` (deja
  enregistre, backend `bk_8257aa914bdc`, thinking on, sortie `json_schema`,
  `max_token:32768`, spec effective
  `bk_8257aa914bdc:google/gemini-3.1-pro-preview|thinking:on|max_token:32768|output:json_schema`)
  apres autorisation operateur de l'endpoint (premiere tentative : HTTP 404,
  politique ZDR du compte excluant les endpoints Google). Meme protocole que
  D-J19 : copie
  de `pilot.db`, jeu inchange de 100 segments apparies (dev 39 / test 61),
  labels `anthropic/claude-sonnet-5.5` fixes, sans re-annotation, 1 passe par
  lot. 20 fenetres re-jugees (wpilot ch. 1-6, 9-18, 20 ; wwitness ch. 1-3) :
  42 appels juge gemini (40 ok, 2 erreurs retentees), 20 paires QA ; latence
  juge mediane 87,6 s, p95 132,7 s, max 152,0 s ; cout juge 5,4827 $ + analyste
  (scene) 0,2539 $ = 5,7367 $, sous le plafond de 8 $. Mesure barre majeure
  (`calibrate --bar major --pair zh-fr`) : kappa dev **-0,040** (exactitude
  0,897), kappa test **0,041** (exactitude 0,787). Barre E.6 : kappa dev
  0,078 (exactitude 0,359), kappa test **0,087** (exactitude 0,443), ECE
  **0,847**. **Garde de capacite : PAS eligible** (kappa test 0,041 <
  `judge_kappa_min` 0,30 et ECE 0,847 > 0,10). Gemini ne depasse pas deepseek
  sur la barre majeure (0,041 vs 0,138) et fait pire en ECE (0,847 vs 0,715).
  **Conclusion : aucun juge teste ne passe la garde ; le controle humain reste
  obligatoire.** Le role `judge` et les seuils sont inchanges ; aucun seuil
  n'est applique.
- **D-J21 (requalification kappa avec le dernier juge enregistre, 02/12/2026)** :
  la requalification est faite avec `openai/gpt-6.1-sol` (backend
  `bk_8257aa914bdc`, thinking on, sortie `json_schema`, `max_token:32768`, spec
  effective
  `bk_8257aa914bdc:openai/gpt-6.1-sol|thinking:on|max_token:32768|output:json_schema`).
  Le modele expose un ladder d'effort low/medium/high/xhigh/max mais aucun effort
  explicite n'est envoye (la ligne du modele ne fixe pas `reasoning_effort`,
  meme protocole que D-J20). Meme cycle que D-J19/D-J20 : copie de `pilot.db`
  alignee sur le role, jeu inchange de 100 segments apparies (dev 39 / test 61),
  labels `anthropic/claude-sonnet-5.5` fixes, sans re-annotation, 1 passe par
  lot ; 20 fenetres re-jugees (wpilot ch. 1-6, 9-18, 20 ; wwitness ch. 1-3).
  Les analyses de scene sont rejouees du cache de la campagne gemini (meme
  contexte, 0 appel analyste) : 38 appels juge gpt, tous ok, 20 paires QA ;
  latence juge mediane 26,6 s, p95 54,7 s, max 68,8 s ; cout juge **1,3551 $**,
  sous le plafond de 8 $. Mesure barre majeure (`calibrate --bar major --pair
  zh-fr`) : kappa dev **-0,040** (exactitude 0,897), kappa test **-0,011**
  (exactitude 0,754). Barre E.6 : kappa dev 0,198 (exactitude 0,590), kappa test
  **0,061** (exactitude 0,475), ECE **0,693**. **Garde de capacite : PAS
  eligible** (kappa test -0,011 < `judge_kappa_min` 0,30 et ECE 0,693 > 0,10).
  **Signal diagnostique** : les 20 fenetres sont toutes verdict `repair` au
  niveau fenetre (gemini aussi 20/20, deepseek 19/20), alors que la barre
  majeure par segment donne des kappa tres differents (-0,011 / 0,041 / 0,138).
  **Hypothese soutenue par cette mesure** : l'ecart vient au moins en partie du
  mapping severite/localisation par segment, pas seulement de la capacite brute
  du modele ; a confirmer par l'unite de diagnostic meme-modele en cours.
  **Conclusion du panel** : sur les trois familles enregistrees, aucun juge ne
  passe la garde. Deepseek reste le plus proche sur la mesure decisive (barre
  majeure test 0,138) ; gpt a la meilleure calibration (ECE 0,693) mais le pire
  kappa majeur test (-0,011) ; gemini est intermediaire (0,041 / ECE 0,847).
  **Recommandation** : conserver le juge configure
  `deepseek/deepseek-v4.1-flash-1017` et ne modifier aucun seuil ; les verdicts
  restent consultatifs et le controle humain reste obligatoire. Le role `judge`
  et les seuils sont inchanges ; aucun seuil n'est applique.
- **D-J23 (diagnostic juge = traducteur, 02/12/2026, non-production)** : pour
  separer un defaut de code/mesure d'un defaut de modele, le role `judge` a ete
  pose sur le **modele du traducteur** (`z-ai/glm-5.3-flash`, backend
  `bk_8257aa914bdc`, thinking on, `max_token:32768`, `output:json_schema`, spec
  effective
  `bk_8257aa914bdc:z-ai/glm-5.3-flash|thinking:on|max_token:32768|output:json_schema`)
  dans une **copie** de `pilot.db` uniquement. Cette violation volontaire de
  D-M9 est un **diagnostic**, pas une proposition de production : la base
  principale et le role configure ne sont pas touches. Meme protocole que
  D-J19/D-J20 : 20 fenetres (wpilot ch. 1-6, 9-18, 20 ; wwitness ch. 1-3), 100
  segments apparies (dev 39 / test 61), labels sonnet-5.5 fixes, 1 passe par lot.
  42 appels juge (40 ok, 2 troncatures a 32768 retentees), cout **0,0914 $**
  (sous le plafond de 8 $), latence mediane 30,4 s / p95 262,8 s / max 298,1 s.
  Mesure : barre majeure kappa dev **-0,040** (exactitude 0,897), kappa test
  **-0,059** (exactitude 0,787) ; barre E.6 kappa dev 0,091, kappa test 0,076,
  ECE 0,746 ; **garde de capacite PAS eligible** (0,30 / 0,10). Diagnostic de la
  tension exactitude/kappa (pli test) : prevalence humaine `repair` **11/61 =
  18,0 %**, machine `repair` 2/61, matrice TP 0 / FN 11 / FP 2 / TN 48, soit
  sensibilite **0,0** et specificite **0,96**, taux d'acceptation machine
  **96,7 %** (dev : 3/39 positifs, TP 0 / FN 3 / FP 1 / TN 35, sensibilite 0,
  specificite 0,97). Sur les 14 segments `repair` du jeu complet, le juge glm
  n'emet **aucun** defaut majeur (11 sans aucune issue, 3 avec un mineur). Les
  20 fenetres portent 15 defauts majeurs glm, tous localises et tous hors des
  100 segments annotes ; les issues brutes et les lignes fusionnees concordent
  (8 segments annotes a issues, 0 perdue). **Conclusion : le kappa bas n'est
  pas un defaut de mapping** ; c'est l'effet attendu d'une classe rare avec un
  juge tres laxiste (accord majoritaire `accepted`, rappel quasi nul) : avec
  pe ~ 0,80 et po 0,787, kappa ~ -0,06 malgre 79 % d'exactitude. Le seul ecart
  de mesure constate est l'inclusion des controles deterministes bloquants dans
  la barre majeure machine (3 segments `repair` par le controle `numbers`, tous
  `accepted` cote proxy) ; il n'explique pas la sensibilite nulle et ne
  justifie aucun changement de code. Comparaison : deepseek 0,138, gemini
  0,041, gpt-6.1-sol -0,011 (D-J21, fusionne dans litellm), glm meme modele
  -0,059 ; hy4-flash arrete par decision operateur, sans chiffres ; les E.6
  restent 0,05-0,09 et les ECE 0,69-0,85. Les donnees
  soutiennent la qualite/severite du juge et le bruit des labels plutot qu'un
  bug de code. **Recommandation** : ne pas utiliser le juge meme modele, garder
  D-M9, investir dans des labels plus nombreux/denses en positifs et dans
  l'alignement de severite ; aucun seuil ni prompt modifie.
- **Audit externe des metriques juge (03/12/2026, `eval-judge-audit-recompute`,
  non-production, sans LLM)** : audit independant en lecture seule des lignes
  brutes du panel `openai/gpt-6.1-sol` (39 segments dev / 61 test, labels proxy
  sonnet-5.5 fixes) avec implementation propre de kappa/exactitude/confusion/
  ECE/fiabilite/prevalence/sensibilite/specificite/localisation/saturation et
  IC bootstrap deterministes (2000 replicats, graine 20261203). **Arithmetique
  reproductible : oui** ; les 9 valeurs reportees concordent a l'arrondi pres
  (ex. major test kappa -0,01105, E.6 test kappa 0,060635), **0 discrepance
  arithmetique**. **Cause de l'ineligibilite : pas un bug de code/mapping** ;
  sous-declaration/sous-localisation du juge (8 segments a issues / 61 en test)
  et prevalence extreme (`repair` 11/61 = 18,0 %, `accepted` E.6 5/61 = 8,2 %) :
  major test TP 1 / FP 5 / FN 10 / TN 45, sensibilite 0,091, specificite 0,900 ;
  E.6 test sensibilite 0,000. **Donnees/labels : SUSPECT, aucun BUG** ; points
  suspects : prevalence, ECE (3 tranches vides, 88,5 % dans la tranche haute),
  split ECE (dev 0,693333 vs test 0,719098), archive brute deepseek/gemini
  absente, stratification (`poem` seulement en dev). **Injection deterministe
  sans LLM** : 16 cas, TP 8 / FP 0 / FN 0 / TN 8, sensibilite et specificite
  1,000 (valide l'appareil deterministe, pas la qualite semantique du juge).
  **Recommandation** : archiver une copie brute par panel, separer metriques
  segment/fenetre et ECE dev/test, ne pas utiliser l'ECE contre des labels proxy
  E.6 comme garde unique, accompagner kappa d'IC et de sensibilite/specificite.
  Aucun seuil, prompt, modele, role, code applicatif ni donnee de production
  modifie ; **J9/R1 non cloture**, adjudication humaine toujours requise.
- **Second rater a l'aveugle Kimi K3.1 Pro (03/12/2026, `eval/judge-second-rater-kimi`,
  non-production, exception d'audit propre)** : audit externe sur chemin jetable et
  base copiee en lecture seule, aucune inscription du modele en base de production,
  aucun appel ecrit dans `llm_calls` de production. Modele
  `moonshotai/kimi-k3.1-pro` (MoonshotAI), famille independante du juge
  `deepseek/deepseek-v4.1-flash-1017` et du proxy `anthropic/claude-sonnet-5.5`.
  Protocole **pre-enregistre et gele avant tout appel** (echantillon stratifie
  deterministe, IDs opaques, grille MQM v5 identique, thinking on, `max_token`
  32768, `output:json_schema`, graine 20261203) : **N = 60** tire d'une population
  de reference de 100 segments (39 dev / 61 test ; 94 eligibles apres exclusion de
  6 `system` ; echantillon 25 dev / 35 test), **20 appels** (20 ok, 0 erreur),
  cout **0,54948057 USD** (projete 5,8303229, plafond 20 jamais depasse). Accords
  barre majeure : juge vs Kimi operationnel exactitude 0,933 [0,867, 0,983], kappa
  0,565 [-0,023, 0,880], sensibilite 0,750, specificite 0,946 ; semantique kappa
  0,302 [-0,053, 0,792] ; Kimi vs proxy exactitude 0,750, kappa 0,017 [-0,143,
  0,250], sensibilite 0,077 ; juge operationnel vs proxy kappa 0,017.
  Barre E.6 : juge vs Kimi exactitude 3 classes 0,533, exactitude reparation
  0,900, kappa 0,032. Localisation exacte F1 0,154, floue F1 0,308 (seule paire
  mesurable, inventaire d'issues proxy absent). **Discontinuites** : juge et Kimi
  concordent sur 56/60 decisions majeures, chacun n'est d'accord avec le proxy
  que sur 45/60 ; saturation non explicative (toutes fenetres 5 repair / 10 flagged /
  5 accepted) ; capacite brute insuffisante (Kimi sous-appelle aussi les positifs
  proxy). Lecture retenue : **label proxy unique en outlier**, plus une composante
  de mapping severite/localisation ; ni saturation, ni pure capacite. Aucun seuil,
  prompt, modele, role, code applicatif ni donnee de production modifie ;
  **adjudication humaine obligatoire et toujours ouverte ; J9/R1 non cloture**.
- **D-J24 (reference humaine designee : Opus 5.5, 04/12/2026)** : decision
  operateur — `anthropic/claude-opus-5.5` est la **reference humaine designee**
  pour la calibration et l'adjudication du juge a compter du 04/12/2026.
  **Perimetre** : calibration/adjudication du juge uniquement ; les autres usages
  du proxy sonnet-5.5 (D-P2, D-J4, labels du jeu annote, E.6) restent inchanges.
  **Rationale** : (a) le proxy sonnet-5.5 est un outlier — Opus vs proxy kappa
  majeur **-0,061**, aucun repair majeur partage, Opus ne repare aucun des 13
  repairs proxy ; (b) Opus a rendu une adjudication aveugle gelee sur les 60
  memes cas (packet aveugle, 25 appels, 0 erreur, 0,706964 USD) ; (c) decision
  operateur du 04/12/2026. **Mesure de recalage sans nouvel appel LLM** : juge
  configure vs Opus kappa majeur **0,302** [-0,050, 0,792], exactitude 0,933,
  sensibilite 0,500, specificite 0,948 (TP 1 / FN 1 / FP 3 / TN 55) ; bras 1/3/10
  kappa **0,366 / 0,294 / 0,222** (operationnel) et **0,474 / 0,366 / 0,266**
  (semantique) ; Kimi **0,302**. Trois classes : juge **0,107**, bras 1/3/10
  **0,066 / 0,035 / 0,015**, Kimi **0,030**. Localisation exacte F1 : juge
  **0,286**, bras **0,321 / 0,286 / 0,327**, Kimi **0,327** ; severite QWK :
  juge **0,308**, bras **0,335 / 0,262 / 0,195**, Kimi **0,255**. **Garde de
  capacite : PAS eligible** pour tous : ECE acceptance juge **0,281**
  [0,163, 0,399], bras **0,251 / 0,229 / 0,244**, Kimi **0,405** — tous > 0,10.
  Le kappa global 0,302 du juge est en outre fragilise par la structure de
  l'echantillon : les 2 seuls repairs Opus sont en test (35 cas), le pli dev
  (25 cas) n'a aucun positif Opus et gonfle le kappa global ; le kappa test du
  juge est **0,278** (< 0,30), ECE test **0,343**. Le bras 1 passe le kappa test
  (**0,453**) mais echoue l'ECE test (**0,302**). **Limites** : Opus est un LLM,
  pas un humain ; il partage la famille Anthropic avec le proxy sonnet-5.5 ;
  n=60, 2 repairs Opus, IC tres larges ; la reference est une designation
  operateur, pas une validation humaine. **Ce que D-J24 remplace** : D-J4
  (proxy = relecture de reference) pour la **calibration/adjudication du juge
  seulement** ; D-J4 et D-P2 restent en vigueur pour les autres usages.
  **Statut** : J9/R1 restent ouverts ; aucun seuil, prompt, modele, code,
  pipeline ou base n'est modifie ; le controle humain reste obligatoire.
  Artefacts : `artifacts/audit/2026-12-04-opus-reference/` (`metrics.json`,
  `summary.md`, `cases.csv`, `inputs.json`) ; script
  `scripts/audit/opus_reference_metrics.py` ; tests
  `tests/unit/test_opus_reference_metrics.py`.
- **Amendement D-J24 (extension a N = 100, 04/12/2026)** : le recalcul initial
  sur 60 cas donnait juge kappa majeur **0,302** / ECE **0,281** ; l'or Opus
  etendu a **100 cas** donne juge kappa **0,115** [IC -0,078, 0,424] / ECE
  **0,319** [IC 0,228, 0,419], proxy kappa **-0,080**, **5 repairs Opus** dont
  le juge en attrape **1** et le proxy **0**. Le 0,302 sur 60 cas etait fragile
  (2 positifs seulement) et est **supersede par N = 100** pour le juge et le
  proxy ; les bras 1/3/10 et Kimi restent sur le recouvrement a 60 cas, faute de
  labels tenus a l'ecart pour eux. Test seul : juge kappa **0,168** / ECE
  **0,375** ; eligibles seuls N = 94 : kappa **0,155** / ECE **0,310**. **Garde
  de capacite : PAS eligible aux deux titres** a N = 100 (kappa et ECE) ; J9/R1
  restent ouverts. Aucun seuil, prompt, modele, code, pipeline ni base modifie ;
  le controle humain reste obligatoire.
- **D-J25 (experience d'alignement de prompt, 04/12/2026)** : aligner la requete
  du juge sur celle du traducteur (typographie avant/apres post-traitement,
  scene complete, desambiguisation des severites critical/major, NOYAU DE LA
  BIBLE) **n'ameliore pas** l'accord avec Opus sur l'echantillon de 60 cas.
  aligned-1 kappa **0,414** contre baseline **0,474** (delta **-0,060**, IC
  -0,402..0,237) ; aligned-3 **-0,023** contre **0,366** (delta **-0,389**, IC
  -0,771..0,000) ; ECE **0,234 / 0,277**, toujours > 0,10 ; le kappa a trois
  classes et le QWK de severite baissent ; la garde de capacite echoue pour
  tous. **Aucun prompt ni seuil de production modifie.** Consequence :
  l'alignement de prompt n'est pas le correctif ; les mesures suivantes sont
  l'enrichissement en classe positive et/ou la refonte de la grille du juge,
  sinon le juge est accepte comme **avis consultatif seulement**. J9/R1
  restent ouverts.
- **D-J26 (positifs de production du juge, 04/12/2026, non-production)** : audit
  cas-temoin aveugle des positifs du juge sur un instantane de production. Le
  snapshot portait **17 lignes QA juge / 16 segments flagges distincts**, dont
  **7 severes (6 major + 1 critical) et 9 mineurs**, et non 15 severes. Audit
  Opus 5.5 aveugle en cas-temoin **N = 32** (16 flagges + 16 controles, 8
  appels, 0 erreur, **0,413704 USD** < plafond 20) : les positifs severes sont
  **7/7 reels a mineur ou pire**, dont **4/7 confirmes major/critical** (PPV
  **57,1 %**, Wilson **25,0-84,2 %**), **3/7 reels mais degrades en mineur**,
  **0 fabrique** ; les positifs mineurs sont **6/9 reels, 3/9 fausses alertes** ;
  les controles donnent **1/16 faux negatif major/critical** (C024, "de la
  Federation" ajoute ; meme entite que C008 flaggee) et **6/16 mineur ou pire**,
  **10/16 propres**. Accord cas-temoin binaire kappa **0,518**, trois classes
  **0,367**, severite **0,285** ; categorie exacte **10/16**. Aucune claim de
  prevalence (echantillon 1:1). **Conclusion** : les positifs severes sont
  reels mais la severite est gonflee ; reparer automatiquement chaque major du
  juge sur-reparerait **3/7** severes, et accepter automatiquement sur
  l'acceptation du juge manquerait **1 major + 5 mineurs** sur 16 controles. Le
  juge est un **triage utile, pas une porte autonome**. **Decision** : le juge
  reste **avis consultatif seulement**, aucun seuil, prompt, modele ni passe
  modifie ; l'investigation des hypotheses modele/passes/prompt/meme-modele est
  **close negative**. Tout travail futur doit etre une refonte de grille avec un
  jeu positif enrichi, ou l'acceptation de l'avis consultatif, jamais un nouvel
  echange de modele ou de passes. J9/R1 restent ouverts. Aucun code, test,
  config, prompt, seuil, juge, UI, migration, artefact ni deploiement modifie
  par cette decision. Script `scripts/audit/production_positives.py` ; tests
  `tests/unit/test_production_positives.py`.
- **D-J27 (juge en avis consultatif comme etat de production cible, 04/12/2026)** :
  decision operateur : le juge reste **avis consultatif seulement** dans l'etat
  de production cible. **Aucune porte autonome** : pas de blocage, pas de
  reparation automatique et pas d'acceptation automatique sur la base du verdict
  du juge. La relecture humaine/Opus et les controles deterministes bloquants
  restent **autoritaires**. **Aucun changement** de seuil (`kappa >= 0,30`,
  `ECE <= 0,10`), de modele (le role `judge` reste
  `deepseek/deepseek-v4.1-flash-1017`), de prompt ni de nombre de passes
  (defaut 3 / renforce 10) tant qu'un remplacement mesure n'est pas approuve.
  **Rationale** : D-J24 (reference Opus 5.5 ; juge kappa 0,115 / ECE 0,319 a
  N = 100, PAS eligible), D-J25 (alignement de prompt negatif), D-J26 (le
  nombre de passes n'explique pas le kappa ; positifs de production reels mais
  severite gonflee, 4/7 confirmes major/critical, 3/7 sur-repares par une
  reparation automatique, 1/16 faux negatif major/critical dans les controles
  et 5 mineurs manques par une acceptation automatique). **Tout changement futur
  du juge** doit etre une **rubrique experimentale** avec un jeu de calibration
  enrichi **pre-enregistre**, un split **test/challenge**, la **garde de
  capacite** et une **approbation explicite de l'operateur** avant production ;
  l'experience **v7 est ouverte** et n'est **pas** une decision de production.
  **Statut** : J9/R1 restent ouverts, aucune cloture ; toutes les decisions et
  notes anterieures restent intactes. Aucun seuil, prompt, modele, code,
  pipeline ni base modifie par cette decision.
- **D-J28 (rubrique experimentale v7 : negative pour l'eligibilite, positive
  pour la severite, 04/12/2026)** : la rubrique experimentale v7 (severite
  stricte mutuellement exclusive, arbre de categories, une issue par segment,
  preuve + localisation, regle de typographie, NOYAU, regle de confiance) a ete
  testee sur **100 cas du panel** (39 dev / 61 test) et **32 cas de production
  en cas-temoin** (16 controles / 9 mineurs / 7 severes), en **1 et 3 passes**,
  **224 appels**, **0,916777 USD** < plafond 25, **2 erreurs de passe sur une
  fenetre**. **Le kappa a la barre majeure s'ameliore nettement** : panel v5
  **0,115** -> v7 **0,469** ; test **0,168** -> **0,570** ; challenge v5
  **0,518** -> v7-1 **0,619**. **L'inflation de severite est corrigee** :
  precision majeure challenge **0,571** -> **1,000**, les trois positifs severes
  de production gonfles **C008/C011/C029** sont degrades en mineur par Opus, et
  v7 n'a **aucun faux positif** sur la barre majeure du challenge. **Cout en
  rappel** : **3/6 repairs Opus manques** sur le challenge ; QWK plus bas ;
  localisation exacte non amelioree. **La garde de capacite echoue partout** :
  ECE acceptance reste **0,26-0,36** sur chaque jeu (panel **0,317 / 0,260** ;
  test **0,358 / 0,292** ; held-out **0,351 / 0,304** ; challenge
  **0,345 / 0,362**), loin au-dessus de 0,10 ; **3 passes ne corrigent pas
  l'ECE** et degradent le kappa challenge (**0,452** contre **0,619**) ;
  **1 passe** est le meilleur bras sur ces preuves. **Decision** : v7 est
  **close comme negative experimentale pour l'eligibilite** (echec ECE), mais
  **preuve positive pour le design de severite**. v7 n'est **pas promue en
  production** ; le juge de production reste
  `deepseek/deepseek-v4.1-flash-1017`, en **avis consultatif seulement**,
  seuils et passes inchanges (D-J27). Prochaines options : correction de la
  calibration de confiance (ECE) ou acceptation definitive de l'avis
  consultatif ; **aucun changement de production** sans une nouvelle
  calibration pre-enregistree passant les **deux jambes** (kappa et ECE) et une
  **approbation explicite de l'operateur**. **Statut** : J9/R1 restent ouverts ;
  D-J19 a D-J27 et les notes de calibration restent intactes ; aucun seuil,
  prompt, modele, code, pipeline, base, UI, migration ni deploiement modifie.
  Artefacts : commit `9ea7297` (`eval-judge-rubric-v7`, artefacts hors depot).
- **D-J29 (calibration de confiance v2 : negative, juge en avis consultatif,
  04/12/2026)** : la calibration post-hoc de la confiance du juge v7 a ete
  testee sur un jeu d'ajustement enrichi de **626 cas** : **39 cas panel dev**
  + **587 cas de production labels Opus** (20 positifs au total, 18 dans
  l'enrichi) ; le **test (61 cas)** et le **challenge de production (32 cas)**
  sont inchanges, disjoints et sans recouvrement. **Verdict combine : FAIL**
  pour le bras primaire **v7-1** (ECE test **0,2565** / challenge **0,2546**)
  et pour **v7-3** (test **0,2331** / challenge **0,2605**) ; le kappa reste
  inchange et bon (v7-1 : **0,570 / 0,619**). L'enrichissement en positifs ne
  supprime pas le decalage de prevalence, la confiance brute porte peu de
  signal (AUC **0,604** test / **0,619** challenge) et tous les bins de
  fiabilite peuples restent surestimes. **Le seul map qui passe numeriquement**
  est une constante sans competence au taux de base de l'ajustement (test
  **0,0798** / challenge **0,0998**) : ce n'est pas une calibration de
  P(accept | confidence), il est explicitement **non eligible** et n'est
  rapporte que comme diagnostic de plancher de prevalence. **Aucun artefact de
  calibration de production n'est eligible** ; `judge_calibration_v7.json` est
  un enregistrement de reproductibilite (`production_eligible = false`).
  **Decision** : le juge de production reste **avis consultatif seulement** ;
  **aucun prompt v7, aucun map de calibration, aucun changement de seuil ou de
  passe, aucune integration**. La voie de la calibration post-hoc est **close
  negative** ; tout travail futur du juge doit soit **refondre la sortie de
  confiance**, soit **accepter l'avis consultatif**, avec une **nouvelle
  calibration pre-enregistree** et une **approbation explicite de l'operateur**.
  **Statut** : J9/R1 restent ouverts ; D-J19 a D-J28, XLSum/Gutenberg et les
  notes de calibration restent intacts ; aucun seuil, prompt, modele, code,
  pipeline, base, UI, migration, artefact ni deploiement modifie. Artefacts :
  commits `e50a515` / `c470b09` (`eval/judge-confidence-calibration-v2`,
  artefacts hors depot) ; rapport `.kilo/reports/eval-judge-confidence-calibration-v2.md`.
- **D-J30 (juge consultatif applique au routage, 04/12/2026)** : decision
  operateur : le juge est **consultatif seulement** dans le routage de
  production. `qa/routing.route` ne renvoie plus `repair` sur un defaut
  `critical`/`major` du juge : ces defauts produisent `flagged` (score
  conserve), comme la confiance basse et le seuil de mineurs. Seuls les
  **controles deterministes bloquants** autorisent `repair` ; un echec
  deterministe `warning` signale sans reparer. `qa/routing.repair_targets`
  n'accepte plus les issues du juge comme defauts reparables : seuls les
  suspects des controles deterministes en echec ciblent des segments ; sans
  cible deterministe, la liste est vide et la fenetre se publie `flagged`
  (invariant 5, jamais de reecriture systematique). Le comparateur
  operationnel de l'audit juge (`evaluation/judge_audit.operational_decision`)
  suit la meme regle. **Inchange** : seuils, calcul du score, statuts par
  segment (jamais `repair`), prompts, modele et passes du juge, seconde chance
  (mecanisme differe distinct, non modifie), logique de re-traduction
  deterministe. D-J27 reste en vigueur ; J9/R1 restent ouverts. Tests :
  `tests/unit/test_routing.py`, `tests/unit/test_repair_targets.py`,
  `tests/integration/test_translation_pipeline.py`,
  `tests/unit/test_audit_judge_metrics.py`.
- **D-J31 (experience juge v8 : run invalide, defaut de harnais, 05/12/2026)** :
  l'experience pre-enregistree v8 (refonte de la confiance par segment,
  severite v7 conservee) a ete executee sur `deepseek/deepseek-v4.1-flash-1017`
  (backend `bk_f00815c91768`, `openrouter`), protocole
  `docs/preregistration-judge-confidence-v8.md` au commit `3ec03a0`, harnais
  `scripts/audit/judge_v8.py` au commit `c6c9667`. **Verdict fige :
  `run_invalide`.** La regle d'exclusion du protocole est declenchee : sur le
  test, **12/61 segments a 0/3 = 19,67 %** depasse le seuil de 5 %, et le
  prealable de couverture echoue (**34/61 = 55,74 %** a 3/3, sous 95 %). En
  consequence, **aucun `v8-B`, aucun second annotateur, aucune promotion** ; les
  metriques sont rapportees mais **non interpretables** car la population
  primaire est invalide. **Cause racine** (diagnostiquee sur le journal brut et
  les payloads figes, sans texte d'histoire reproduit) : 10 des 40 lots du panel
  ont perdu au moins une passe et 5 lots ont perdu les trois ; le modele ne
  renvoyait `segment_acceptance` que pour les segments presents dans la fenetre
  source et omettait les segments presents uniquement dans la traduction
  candidate ; `ParsedOutput.valid` etant tout-ou-rien, une omission invalide la
  passe entiere, et 25 segments (12 test, 13 dev) tombent a 0/3. **Aucune panne
  de transport, 5xx ni troncature** ; les 23 payloads en erreur sont des
  `segment_acceptance` invalides (entrees omises) apres les 2 tentatives. C'est
  une interaction harnais/payloads figes (commit `c6c9667`, payloads v7 figes),
  pas une defaillance modele/backend, et elle n'a pas ete modifiee en cours de
  run. **Metriques (non interpretables, primaire invalide)** : test n=34 a 3/3,
  kappa majeur **indefini** (0 `repair` Opus dans la population test
  survivante), ECE **0,401765** [0,253162, 0,560588], BSS **-0,580058**
  [-1,612730, -0,139131], AUC **0,656140** ; challenge n=32, kappa **0,452055**,
  ECE **0,310938**, BSS **-0,233684**, AUC **0,710526** ; enrichi (diagnostic)
  ECE **0,171738**, BSS **-0,067539** ; panel_dev (diagnostic) ECE **0,214583**.
  Predictions : **P1** echoue sur la jambe kappa test (indefini), **P2** echoue,
  **P3** echoue sur la jambe BSS, **P4/P6** passent, **P5** echoue sur
  test/dev/enrichi. **Appels et cout** : 489/489 payloads executes, 519
  tentatives HTTP, 466 ok, 23 erreur, 0 split, 0 not_run ; cout
  **1,16308054 USD** sur un plafond de 25 USD, point de controle a 80 % non
  atteint, `consecutive_failures = 0`. **Artefacts** sur `ai`, gitignores et
  contenant du texte d'histoire (reference de chemin seulement, contenu non
  copie dans les docs) :
  `<remote-workspace>/workspaces/wt-kilo-worktrees-chore-judge-v8-run-606759-61ffc09808/artifacts/audit/2026-12-04-judge-v8`
  (`manifest.json`, `metrics.json`, `metrics.md`, `raw.jsonl`, `payloads.jsonl`,
  `prompt_v8.md`). **Note d'environnement d'execution** : `tf-web` a ete recree
  en externe pendant le run avec l'image `translation-factory:litellm-94cbaaf`
  le `2026-12-05T00:49:47Z`, a la demande de l'operateur, par un autre agent ;
  le harnais n'a pas ecrit dans la base de production. **Suite** : v8 est
  **close comme `run_invalide`, pas comme negatif scientifique** ; le protocole
  **ne doit pas etre rejoue tel quel**. Prochaine etape : un **pre-enregistrement
  v8.1** qui corrige l'interaction segments presents uniquement dans la
  candidate / validite tout-ou-rien de la passe (construction des payloads et
  completude de la sortie par segment) et definit la detection d'un tel defaut
  de harnais avant tout run payant ; v8.1 n'est **ni concu ni execute** par
  cette unite, il reste soumis a l'approbation de l'operateur. **Statut** :
  J9/R1 restent ouverts ; **aucune promotion, aucun changement de production** ;
  seuils, modele et passes inchanges.
- **D-J32 (experience juge v8.1 : negative claire, 05/12/2026)** : la reparation
  de payload pre-enregistree v8.1 (17 lignes source candidate-only sur 11 lots)
  a ete executee puis notee sur `deepseek/deepseek-v4.1-flash-1017` (backend
  `bk_f00815c91768`, `openrouter`), protocole
  `docs/preregistration-judge-v8.1-payload-repair.md` au commit `5f2bc5a`,
  harnais `scripts/audit/judge_v8.py` au commit `5eba140` ; le protocole v8
  (`3ec03a0`) et son harnais (`c6c9667`) restent la reference de provenance.
  **Reparation deterministe** (`network_calls = 0`) : entree **489** payloads,
  **33** modifies, **456** identiques octet pour octet, 11 lots affectes,
  17 lignes source inserees (51 occurrences), hash d'entree `dcf52c42...` ->
  hash repare `e0e6d9ff...` ; fusion **33 ecartes / 456 conserves / 33 nouveaux
  / 489**, idempotente. **Couverture** : test **61/61** a 3/3, challenge
  **32/32** a 3/3, panel_dev **39/39**, enrichi **587/587**, **0 exclu** ; les
  deux prealables (couverture et exclusion) sont satisfaits. **Verdict fige :
  `negatif_clair`.** Test : kappa majeur **0,375427** (`>= 0,30`, passe), ECE
  acceptance **0,373934** (`> 0,10`, echec), BSS **-0,510058** (echec, IC
  [-1,158970, -0,166370]) ; challenge : kappa **0,452055** (passe), ECE
  **0,310938** (echec), BSS **-0,233684** (echec, IC [-1,192677, 0,217834]).
  L'ECE depasse **0,20** sur les deux jeux, d'ou `negatif_clair` ; AUC test
  **0,668132**, challenge **0,710526**. **Reference v7 sur la meme population
  et le meme evenement** : ECE test **0,358115**, challenge **0,345313**, AUC
  **0,604396 / 0,619433** ; la probabilite par segment v8.1 est **plus
  surestimee que le scalaire v7 sur le test** et son BSS est negatif sur les
  deux jeux. **Predictions** : **P1** passe la jambe kappa mais le test
  (**0,375**) est **0,195 sous v7-3 (0,570)**, hors bande diagnostique
  +/-0,10, le challenge replique (0,452) ; **P2** echoue ; **P3** echoue sur le
  BSS malgre l'amelioration directionnelle de l'AUC (+0,064 test, +0,092
  challenge) ; **P4/P6** passent ; **P5** echoue sur test/dev/enrichi et passe
  sur challenge. **Aucun `v8-B`** (reserve a `inconclusif_calibration`),
  **aucun second annotateur** declenche, **aucune promotion** ; J9/R1 restent
  ouverts. **Appels et cout** : 33/33 payloads repares, 34 tentatives HTTP,
  33 ok, 0 erreur, 0 split, cout **0,07148361 USD**. Le protocole v8.1 fixait
  un plafond de 5 USD et un arret a 4 USD, mais le harnais a utilise le
  `CostGuard` v8 (25 USD / 20 USD) ; la depense reelle est tres en dessous des
  deux et aucun parametre de plafond n'a ete change. C'est un **ecart de
  harnais a corriger avant tout run plafonne futur**, pas un echec du run.
  **Conclusion scientifique** : l'elicitation d'une probabilite d'acceptation
  par segment sur echelle ancree est un **negatif clair** sur la population
  reparee (BSS < 0 sur les deux jeux, ECE > 0,20) ; cela **ferme la voie
  d'elicitation de confiance v8/v8.1**, qui ne doit **pas** etre rejouee telle
  quelle ni par variantes cosmetiques. La prochaine etape est une **decision
  operateur** entre (c) un jeu enrichi/or correctement puissant avec un
  second annotateur et (e) formaliser l'avis consultatif comme etat durable ;
  les deux laissent J9/R1 ouverts. **Lecon de harnais durable** : le defaut
  latent des payloads du panel v7 est repare dans le harnais (segments
  candidate-only + fenetre d'union), et il affectait l'interpretation de v7
  (v7 n'avait pas de regle de couverture par segment) ; ce n'est pas un bug
  propre a v8. **Artefacts** sur `ai`, gitignores et contenant du texte
  d'histoire (reference de chemin seulement, contenu non copie dans les docs) :
  `<remote-workspace>/workspaces/wt-kilo-worktrees-chore-judge-v8-1-run-c40f-157b127b1b/artifacts/audit/2026-12-05-judge-v8.1-run`.
  **Statut** : J9/R1 restent ouverts ; aucune promotion, aucun changement de
  production ; seuils, modele et passes inchanges.
- **D-J33 (juge avis consultatif comme etat cible durable, 05/12/2026)** :
  decision operateur : le juge est **avis consultatif seulement de facon
  durable**, etat cible assume et non repli temporaire. La production reste
  inchangee : `deepseek/deepseek-v4.1-flash-1017`, 3 passes par defaut (10 en
  renforce), seuils `kappa >= 0.30` / `ECE <= 0.10` ; ses verdicts ne font que
  **signaler et scorer** (`flagged`) et ne declenchent **jamais** de reparation
  automatique ; seuls les **controles deterministes bloquants** autorisent
  `repair` (D-J27/D-J30, invariant 5). **Justification** : v8 est close
  `run_invalide` (D-J31, defaut de payload latent herite de v7, pas un negatif
  scientifique) et v8.1, apres reparation deterministe a couverture complete
  (61/61 test, 32/32 challenge), est un **negatif clair** (D-J32) : ECE
  **0,373934** test / **0,310938** challenge (> 0,10 et > 0,20, negatif clair),
  BSS **-0,510058** / **-0,233684** (< 0) malgre kappa **0,375427** / **0,452055**
  et AUC **0,668132** / **0,710526**. La severite v7 est utilisable ; la
  confiance n'est pas calibree ; aucune porte autonome n'est justifiee. La
  relecture humaine / Opus reste autoritaire. **Avenues closes** : elicitation
  de confiance v8/v8.1, panel de modeles (deepseek/gemini/gpt/glm), ablations
  de passes 1/3/10, calibration v1/v2, re-runs de la rubrique v7. **Statut** :
  J9/R1 restent **OUVERTS mais parques** (cette decision ne les cloture pas) ;
  tout travail futur sur le juge exige une **nouvelle decision operateur
  explicite** et une **nouvelle hypothese pre-enregistree** ; ne pas rejouer
  v8/v8.1 ni leurs variantes cosmetiques. Reference D-J31/D-J32.
- **D-J2 (application du jeu B-8)** : l'application manuelle des valeurs calibrées
  (`ts-2026-10-30`) est **reportée** jusqu'au verdict de capacité de D-J1 (la
  calibration a été mesurée avec l'ancien juge).
- **D-J3 (`judge.md`)** : feu vert pour rafraîchir la ligne « Entrée » du prompt du
  juge (blocs B-7 : arc, continuité, scène compacte) — **grille et seuils inchangés**
  (E.17.4 ter respectée pour ce qui décide des verdicts) ; coût nul, le re-juge D-J1
  re-clé tout de même (`prompt_fingerprint` + modèle).
- **D-J4 (relecture du jeu annoté)** : le proxy `anthropic/claude-sonnet-5.5` **remplace
  l'humain** pour la relecture du jeu annoté (D-P2 étendue, 30/10) — les κ inter-modèles
  sont la mesure de référence ; la relecture humaine reste une amélioration souhaitable,
  plus une exigence.

---

## 5. Feuille de route

Ordre : **J1 -> J2 -> J3 -> J4 -> J5 -> J6 -> J7 -> J8**, puis J9 (decisions SOTA avance,
tranchees le 02/12/2026). J9 ouvre **J10** (instrument de qualite independant), **J11** (style
mesure) et **J12** (series completes). J10 et J11 sont independants ; J12 peut demarrer en
parallele, avec S12.1 avant S12.2/S12.3 et S12.4 en dernier. Chaque jalon
se clôt par : `mypy --strict`, `ruff`, suite complète verte, non-régression zh→fr, mise à jour de
la CHECKLIST, et — dès J2 — une ablation (§7).

### J1 — Prérequis de mesure *(nouveau, bloque tout le reste)*

- **V-8a** *(livré le 27/10 : `JudgePass.issue_keys`)* : `JudgePass` persiste, par passe, les clés d'issues `(segment_id, category, severity)`
  (pas les descriptions : volume borné) ; champ optionnel, anciennes lignes lisibles (régime de
  `batching_version`), inclus dans `to_dict()` (provenance). Prérequis de l'accord inter-passes et
  trace naturelle de la décision `needs_confirmation` de B-4. **À faire avant toute exécution
  réelle.**
- **Baseline** : poser un tag sur `bc03800` (dernier commit avant la première tranche du plan
  qualité) et un tag sur le HEAD courant ; ces deux états sont les points « 0 » et « A+B » des
  ablations.
- **Pilote de 20 chapitres** (`bench --witness`, tarifs réels) sur une œuvre ; fumée E2E
  non-chinoise (en→fr puis fr→en) ; modèle de coût **recalculé** : coût du juge séparé (10 passes,
  confirmation, rondes de réparation), à comparer au modèle d'`architecture.md` §13 (juge ≈ 2,5× la
  source, caduc).
- **Jeu annoté** (grille MQM identique humain/machine, aveugle) : ≥ 60 segments par paire
  stratifiés dialogue/action/poésie/lore dense, **dont une œuvre peu diffusée** (contamination) —
  **témoin fourni** (29/10) : `example/unseen text/` (« The Silent Scream », versions `zh` et `en`,
  ~27 / ~37 Ko, hors git comme tout `example/`) ; séparation dev/test fixée à la constitution
  (§2.1). **V-16 livré le 29/10** :
  `evaluation/annotation.py` + CLI `annotate-export` (feuille aveugle, échantillon stratifié
  déterministe, découpage `sha256(chapter_id) mod 2` fixé à l'export) et `annotate-merge` (fusion
  des décisions humaines avec la sortie machine persistée au format de `calibrate`, plis dev/test
  ceux de l'export). Protocole d'exécution du pilote : Annexe E ; bilan chiffré : `scripts/pilot_report.py`.
- **Corpus `example/`** (zh→en, 20 chapitres, traduction de fans, ignoré par git, œuvre protégée) :
  mesure locale uniquement, jamais versionné ni envoyé à un tiers par une sonde. Il ne calibre ni
  zh→fr, ni en→fr, ni une quelconque qualité éditoriale.

### J2 — Clôture du lot B

- **B-6 (reste) — livré le 29/10** : (1) chaque contrôle **collecte tous** ses segments fautifs
  (`segment_ids` complet, `details` tronqué à 5 fragments + reliquat compté) ; (2) **re-juge
  renforcé** (mode 10 passes) avant `flagged`, déclenché par le **désaccord inter-passes**
  (fraction de passes en désaccord sur la présence d'un défaut `major+`, calculée sur
  `JudgePass.issue_keys` **par lot** — `qa.judge.interpass_disagreement`) — **pas** par la
  confiance auto-déclarée tant que H9 n'est pas tranchée ; seuil fixé avant mesure le 29/10 :
  `1/3` (`Settings.judge_disagreement_rejudge`, §6.3). Note : le mode renforcé est déjà
  déclenché a priori sur les fenêtres à enjeu (`is_hard_window` ou risques de scène) ; le re-juge
  a posteriori ne concerne que le verdict `flagged` (pas `repair`, qui re-juge à chaque ronde).
- **B-7** : `build_judge_messages` ajoute les blocs **arc** (`blocks[1]`), **continuité**
  (`blocks[3]`) et une version **compacte** de l'analyse de scène (locuteurs, registre par segment) ;
  `slice_context` les garde en tête de chaque lot ; `plan_judge_batches` les compte
  (`JUDGE_STRUCTURED_REQUEST_TOKENS`).
- **B-8** : jeu annoté (J1) ; `calibration.py` rejoue poids MQM, `MQM_FAIL_THRESHOLD`, seuil de
  confiance, mode de confirmation, **sur dev**, évalue sur **test** ; rapport kappa ; **garde de
  capacité du juge** (kappa minimal par paire : en dessous, le rôle n'est pas éligible à porter le
  routage) ; **précision de la confirmation** (H15) ; résultat figé dans un `ThresholdSet` daté
  (§2.1) qui estampille `qa_results`. Les seuils `generic_*` sont figés par leurs sondes (V-13), pas
  par B-8.
- **B-9 (reste)** : `check_ratio` applique une **politique de calibration à trois niveaux** : (1) paire calibrée (`RATIO_BOUNDS` présent) : bornes mesurées par type de segment, état `pair`, comportement historique ; (2) paire non calibrée : défauts génériques par **famille de scripts** du source (`LanguageProfile.ratio_bounds`), état `default` explicitement marqué non calibré, `warning` seulement (aucune paire n'exige son propre corpus pour tourner) ; (3) au-delà de `RATIO_ONLINE_MIN_SAMPLES` = 30 segments **mesurés** dans la fenêtre (plancher `ratio_min_source_chars` appliqué), bornes **en ligne** `median*0.4..median*3.0`, élargies aux bornes de famille pour rester au moins aussi permissives, état `online` avec provenance (`samples`, `median`, `bounds`, `source_family`). `ja->fr` reste en `default` jusqu'au seuil, sans blocage ; les bornes proposées par la sonde (V-7) restent consultatives ;
  `check_numbers` à **frontières** (`(?<!\d)…(?!\d)`), séparateurs par profil, chiffres chinois via
  `chinese_to_int`, table « nombre en lettres » optionnelle par cible ; `check_dialogue_punctuation`
  via `TypographyProfile` de la **cible** (débloqué pour `fr`/`none` ; autres profils avec E-1).
- **V-8** : `calibration.py` gagne `reliability_table` + `ece` (seuil ≤ 0,10) ; sonde
  `judge_agreement` (dépend de V-8a) ; comparaison « désaccord inter-passes vs confiance » (H14).
- **V-13** : banc faux positifs/faux négatifs de `copy_of_source`, `target_script`,
  `target_language_id` (négatifs réels = traductions anglaises de `example/` ; positifs fabriqués
  = cible = source ; cas temoin epingle (voir `test_probes.py`) ; **02/12 : corpus latin->latin
  ferme** - fixture `v13-latin-copy-corpus.jsonl` 0/25/50/100 %, detection 100 % et 0 % sans
  alerte, `copy_similarity`). Decision de promotion de `target_script` /
  `target_language_id` en attente de mesure sur ce corpus. Verdict `ok` requis pour garder un de
  ces controles en `blocking` (§2.2).
- **A-6 (reste)** : marge `second_chance_min_gain` mesuree en contexte reel le 02/12/2026
  (A/B apparie, 23 fenetres wpilot+wwitness, juge substitue deepseek-v4.1-flash thinking:off).
  Gain brut moyen +0,0097 (IC95 -0,0113..+0,0292), 15/8, signe p=0,21 ; 0,05 selectionne 0/23
  fenetre (4 depassent +0,05 en score seul, mais rang/acceptes les bloquent). Conclusion :
  0,05 conserve sans changement, porte inerte sur cet echantillon ; requalification du candidat
  seconde chance requise avant ouverture par defaut.
- **K3 — requalification κ du juge (03/11, D-J17 — mesure faite, dette
  actée)** : cycle complet D-J13 exécuté sur le jeu apparié D-J8 (39 dev /
  61 test, corpus glm, votes uniformisés par `rejudge`, fills proxy en
  cache). Mimo-flash non éligible (κ test −0,084, rappel 0/11) → juge
  basculé sur `qwen/qwen3.8-flash|thinking:on|max_token:32768|json_schema`
  : κ test **−0,011** (rappel 1/11) — **toujours sous la garde 0,30**,
  juge retenu mais explicitement « pas au niveau » (décision opérateur).
  **Historique** : qwen n'est plus le juge courant depuis le 02/12/2026 (D-J18).
  Conséquence opérationnelle : verdicts du juge sous contrôle humain
  (flag = donnée de comparaison, jamais une garantie). La requalification a
  repris le 02/12/2026 avec le juge de substitution deepseek (D-J19) :
  kappa test 0,138, garde de capacite 0,30 non franchie, PAS eligible ; aucune
  requalification n'est en attente, une nouvelle mesure ne se justifie que si un
  modele plus fort est disponible. B-8 re-sweepé : poids `25/5/1/0`,
  seuil d'échec 10, confiance 0,80 (application manuelle toujours la
  règle, D-J2).

### J3 — Robustesse source et sortie *(promu : défauts de classe A)*

- **E-5b — paratexte de traducteur/éditeur (V12)** : le mécanisme existe
  (`CleanerRules.author_note`, `ingestion/cleaner.py`) ; correctif = **règle de profil** (`en`,
  `fr`, … : `Translator:`, `Editor:`, `Translated by`…, ancré en début de ligne, ligne courte,
  jamais de mot-clé d'une langue dans le chemin par défaut de `other`) **plus un repli structurel
  agnostique du script** : une même ligne courte répétée en tête de ≥ 80 % des chapitres est du
  paratexte (seuil fixé avant mesure ; revue humaine via le rapport d'ingestion). **Rien n'est
  supprimé sans trace** : le paratexte retiré va dans `chapter_author_notes` avec sa cause
  (`rule` | `repeated-header`). Effet : plus de crédits dans l'IR, ni traduits, ni extraits en
  entités (« Strivon », « Ash », « Geoffrey_ »). Tests sur extraits minimaux versionnés (« The
  translator nodded. » conservé ; répétition 20/20 détectée, 2/20 non ; idempotence de `clean`).
  Sonde **V-14** (précision/rappel de la détection).
- **E-5 — notes d'auteur** *(livré le 04/11)* : persister `Chapter.author_notes` (table, migration), webui, non
  traduites par défaut, option d'export « section Notes » ; règles `author_note` par profil source.
- **F-7 — fenêtrage adaptatif de la traduction** *(livré le 04/11)* : découpage a priori au-delà d'un seuil estimé de
  tokens de sortie (modèle `plan_judge_batches`), **repli par division** sur `LlmTruncatedError`,
  chevauchement de continuité intra-chapitre, `context_hash` par sous-fenêtre, `complete_resilient`
  comme pour la scène. Un chapitre long ne doit plus échouer entièrement.

### J4 — Lot E : typographie par profil, titres, profils, export

> **Livré le 04/11/2026** (E-1/E-2 hors-`fr`, E-4, E-6, E-7, indicateur de prompt) :
> migration `0024` (`work_metadata` + `translations.prompt_fingerprint`) ; l'étape
> « métadonnées » est un sous-temps du stage `translate` (local/jobs) **et** une activité
> `work_metadata_activity` du workflow durable ; les `ratio_bounds` des profils E-6 sont
> provisoires (calibration V-7).

- **E-1** `TypographyProfile` : profils `en`, `es`, `de`, `it`, `ru`, `ja`, `zh`/`ko` ; `other` =
  identité **déclarée** ; casse de titre `sentence | title`, `dialogue_style quotes | dash`.
- **E-2** Répartition (D-Q5) appliquée à `fr` (livrée) puis aux autres profils. Points tranchés :
  espaces avant `: ; ! ?` et `»` = déterministe **par normalisation puis insertion** (gardes :
  `://`, `\d:\d`, nombres, balisage, code) ; guillemets/apostrophes/suspensions/tirets = déterministe ;
  **casse des titres** = convention portée par le profil (`fr` garde `title` par défaut, comportement
  spécifié et testé) ; **`1,234` conservé** (ambiguïté décimale documentée) — le sens relève du LLM
  + `check_numbers` ; **ordinaux** : résidus anglais seulement, `1re` seulement si le genre est
  connu (lot C), sinon non touché + `warning` ; **tiret de dialogue** = décision de profil, le
  post-traitement convertit ; noms propres/termes/registre = LLM + bible (`check_names`).
- **E-3** Idempotence par profil (déjà paramétrée sur le registre) + golden files par profil.
- **E-4** Titres traduits : segment `title` (sans renuméroter les segments existants — invariant 1),
  traduit avec la bible, jugé, haché ; titre de l'œuvre/auteur via une étape « métadonnées » ;
  libellé de chapitre issu du profil cible (`chapter_label`), repli générique `#N` ; description DC
  et glossaire par profil. Migration : segments `title` créés à la ré-ingestion ou par commande.
- **E-6** Profils déclaratifs `ko`, `ru`, `de`, `es`, `it`, `pt` (chapitrage, `politeness` T-V,
  `term_rules` avec flexions, `dialog_quotes`, `script`, `typography`, ratios par famille) ; `other`
  = repli avec avertissement visible ; un profil entre au registre avec un jeu minimal de tests.
- **E-7** EPUB : TOC hiérarchique (arc → chapitre), JSONL avec `context_hash`, modèle, statut,
  auteur de la décision.
- **Écran de relecture** : indicateur « produit par une version antérieure du prompt » (§2.3).

### J5 — Pré-passe v2 *(un seul changement de schéma d'extraction)* — **livré le 04/11**

Regroupe C-1/C-2, D-2, D-3, D-4, D-5, D-6 ; **un seul rejeu** de la pré-passe pour les œuvres déjà
traitées. Migrations nullables, sans backfill.

*Note de livraison (J5, 04/11) :* tout le périmètre ci-dessous est en place. **C-1** : schéma
d'extraction étendu (`gender` + `gender_evidence`, `disambiguator`, `alias_of`, `honorific`,
`self_refs`, `statut`/`camp` des faits) dans `models/prepass.py`, `prompts/v5/extract.md/.json` et
`format_extract_prompt` (placeholders `__GENDERED_SOURCE__` / `__HAS_GRAMMATICAL_GENDER__`, drapeaux
`LanguageProfile.gendered_source` / `.has_grammatical_gender`, repli `other` = ne pas deviner).
**C-2** : table `person_markers` (append-only : votes de genre, auto-désignations, honorifiques),
`entities.gender` + `gender_from_chapter` réduits par `reduce_gender` (vote majoritaire pondéré par
les preuves — évidence source × 2 ; une transition explicite l'emporte à date). **D-2** :
`languages.compact_form_key` (latin garde espaces/apostrophes : « Ma Ry » ≠ « Mary » ; han/kana
effacent : « 林 黛 玉 » ≡ « 林黛玉 »), `AliasIndex` à frontières de mots (`source_language` = règle
du profil source, repli par script de la forme) — « Han » ≠ « Hannah » à l'index et même plus
candidat de fusion (contenance bornée par le mot). **D-3** : `_alias_messages` et `_validate_type`
portent 2–3 extraits `segment_id` + les relations/faits déjà extraits ; validation par **lots**
(`AliasBatchResolution`, `_VARIANT_BATCH_SIZE = 10`) à couverture totale — le plafond 100 est
tombé, le **reliquat** (paires sans verdict) est compté (`ResolvedEntities.reliquat`, bilan A-8) ;
seuil de longueur par script (`TermRules.variant_min_len`) ; sonde `variant_cap` adaptée (reliquat
structurel, seuil 0). **D-4** : `EntitySplit` (validation LLM de séparation d'homonymes sur
désambiguïsants divergents), lien **daté** `entities.alias_of` + `alias_of_from_chapter` (la date
est le chapitre de révélation, jamais la première occurrence — les deux entités restent distinctes,
pas de fusion ; test H3 étendu). **D-5** : `CharacterFact.statut`/`camp`/`supersedes_ids`, fold
périodique `fold_facts` (au-delà de `models.bible.FACT_CARD_LIMIT = 8` : condensé daté du plus
grand chapitre replié, contradictions → le survivant est conservé, `FactFold`), fiche bornée à la
lecture (`_facts_a_date`). **D-6** : guide de style sur extraits source stratifiés
(`source_excerpts`, `segment_id`), `StyleGuideContent.idioms_fixed_expressions` +
`address_and_names`, prompt neutre (plus de règle zh/ja en dur), lecture tolérante de l'ancienne
clé `chengyu`. `CONTEXT_RENDER_VERSION` → 4 (campagne 1). Migration : `0025` (`entities.gender`,
`gender_from_chapter`, `disambiguator`, `alias_of`, `alias_of_from_chapter`,
`character_facts.supersedes_ids`/`statut`/`camp`, table `person_markers`) + rejeu SQLite de
`0024` (`translations.prompt_fingerprint`, colonne livrée sans correctif) dans
`SQLITE_COLUMN_PATCHES`. Reste à J6 : rendu du genre (`entity_refs.gv`, C-3), QA d'accord (C-4),
consommation du lien `alias_of` dans le rendu et l'index (D-1).

- **C-1 schéma d'extraction** : `ExtractedEntity.gender ∈ {masculine, feminine, neuter, plural,
  unknown}` + `gender_evidence` (fragment source) ; `ExtractedAddress.honorific` ; `ExtractedSelfRef`
  (auto-désignation 俺/僕/私, « je »/« moi » avec registre) ; `prompts/v5/extract.md/.json`
  paramétrés par `gendered_source` (source) et `has_grammatical_gender` (cible) ; « ne pas deviner :
  `unknown` plutôt qu'inventer ».
- **C-2 persistance** : `entities.gender` + `gender_from_chapter` (transitions) ; marqueurs de
  personne append-only ; réduction par **vote majoritaire pondéré par les preuves** (une transition
  explicite l'emporte à date) ; `auteur ∈ prepass | human | inherited`.
- **D-2 index d'alias source-aware** : frontières de mots du profil **source** après l'automate
  (scripts à espaces) ; sous-chaîne conservée pour les scripts sans espaces ; extraction de **toutes
  les surfaces fléchies** ; `_compact` ne retire plus apostrophes ni espaces internes en latin ;
  tests : « Han » ≠ « Hannah », « Ma Ry » ≠ « Mary ».
- **D-3 fusions avec contexte, sans plafond silencieux** : 2–3 extraits (`segment_id` + court texte)
  et relations/faits déjà extraits dans `_alias_messages` et `_validate_type` ; plafond 100
  remplacé par un traitement **par lots** avec **bilan du reliquat** (A-8) ; seuil de longueur par
  script. La sonde `variant_cap` est adaptée (mesure du reliquat).
- **D-4 homonymes, titres évolutifs, **révélation d'identité** (Q10)** : champ `disambiguator` ;
  conflit même nom / contextes divergents → validation LLM de séparation (`split`) ; **lien daté
  `alias_of(from_chapter)`** : la date d'une fusion d'alias (« le vieux mendiant » = « l'Empereur »)
  est le chapitre de **révélation**, pas la première occurrence de la surface. Corrige le défaut
  actuel : `Alias.from_chapter = min(chapters)` et `Entity.revealed_at_chapter = chapters[0]` sont
  des premières apparitions, donc D-1 ne ferme pas ce cas. Le test H3 est étendu à cette sémantique.
- **D-5 fiches à date bornées** : plafond de `K` faits par entité, fold périodique, `supersedes`
  pour les faits contradictoires issus de la pré-passe ; champs `statut`/`camp`.
- **D-6 guide de style sur extraits** : 3–6 extraits source stratifiés (`segment_id`) en plus des
  résumés ; `chengyu` → `idioms_fixed_expressions` ; champ `address_and_names` ; rendu neutre ;
  lecture tolérante des anciens guides.

### J6 — Assemblage du contexte et rendu *(campagne 1 : monte `CONTEXT_RENDER_VERSION` à 5)* — **livré le 05/11 (hors D-9)**

- **C-3 rendu et hash** : ligne d'entité `genre : féminin` / pronoms attendus ; `entity_refs` gagne
  `gv` (version de genre) ; matrice d'appel **dirigée** (`A → B : vous`) avec plage et niveau
  (`familier/neutre/respectueux/honorifique`) au-delà de tu/vous (P9).
- **C-4 QA d'accord** : contrôle déterministe optionnel quand la cible a du genre (marqueurs par
  profil cible : pronoms, déterminants, participes) ; démarre `warning`, promu `blocking` par sonde
  (§2.2). **C-5** webui : genre éditable (`auteur="human"`, invalidation), indicateur « N entités
  de genre inconnu ». **C-6** `translate-constraints.md` : respecter genre/pronoms fournis.
- **D-1 (reste)** : consommer `alias_of(from_chapter)` (D-4) dans le rendu et l'index ; `present`
  filtré sur révélation, pas seulement première occurrence.
- **D-7 résumés** : troncature **par la tête** (jamais la fin de l'arc) ; **état de fin d'arc**
  structuré (matrice d'appel + faits retenus + entités actives) injecté au début de l'arc suivant
  (invariant 8 : point de départ des arcs parallèles) ; plafond de résumé d'œuvre proportionnel ;
  repli mécanique de `bound_summary` visible (A-8).
- **D-8 noyau et budget de préfixe** : critère composite (chapitres distincts × poids du type,
  priorité `role == protagonist`) ; lignes avec alias et stratégie ; **budget de préfixe** en tokens
  (guide + résumé d'œuvre + résumé de série + noyau) avec **dégradation déterministe** (noyau
  périphérique d'abord, puis résumés) — jamais de troncature silencieuse.
- **D-9 découverte d'entités nouvelles** (phase « delta » en fin d'arc ; subsume l'ancien C3.4).
  **Conflit d'invariants arbitré** : invariant 2 (bible « enrichie en continu ») vs invariant 8
  (« bible v0 gelée ») ne se contredisent que si le delta modifie la bible *pendant* qu'un lot
  d'arcs la lit. Arbitrage : le delta s'exécute **entre** deux lots d'arcs et en fin de run ; les
  arcs d'un lot partent de la **même** version ; les entités découvertes sont append-only
  (`auteur="delta"`), ne modifient aucune décision existante ; `invalidate_stale` ne marque que les
  chapitres dont la fenêtre **contient** la nouvelle forme (le `context_hash` ne porte que les
  entités `present`) ; une entité `delta` reste **non décidée** jusqu'au `namer`.

*Note de livraison (J6, 05/11) :* le périmètre est en place **hors D-9** (reste à concevoir la
mécanique de découverte delta — cf. CHECKLIST). **C-3** : ligne d'entité `genre :` + `pronoms
attendus` (régime **à date** via `models.bible.gender_at_date` : marqueurs ≤ N, décision humaine
sans vote, repli sur la colonne de régime ; anti-spoiler strict), `entity_refs` gagne `gv`
(digest de la ligne rendue — clé **que si** rendue) et `ao` (lien d'alias daté), plus `t` (type
rendu) ; matrice d'appel **dirigée** (`A → B : forme employée par A vers B`) avec niveau
(`ExtractedAddress.niveau` extrait, `address_matrix.niveau` — P9, migration `0026`). **C-4** :
`check_gender_agreement` (marqueurs par profil cible `GenderRules` — fr : pronoms sujets +
participes au verbe être ; autres cibles inertes en attente de calibrage, jamais un marqueur
approximatif), `warning` par défaut (promotion `blocking` subordonnée à la mesure), banc
contrastif **V-15** (`test_gender_agreement_cases.py`, précision = rappel = 100 % sur l'enveloppe,
demi-erreur « il est venue » = FN documenté). **C-5** : `edit_gender` (marqueur
`auteur="human"` append-only — jamais re-tranché, garde dans `persist_entities`), route
`PATCH …/entities/{id}/gender`, sélecteur webui + indicateur « N entités de genre inconnu ».
**C-6** : `translate-constraints.md` (respecter genre/pronoms fournis). **D-1 (reste)** :
`alias_of(from_chapter)` **consommé** — ligne `identité : alias de X (révélé au chapitre N)` dès la
révélation, `present` étendu à la cible à la révélation (pas avant) ; test H3 étendu. **D-7** :
troncature **par la tête** partagée (`languages.truncate_head` — `_clip_summary` et
`bound_summary`, jamais la fin de l'arc), **état de fin d'arc** dérivé de la bible à la date de fin
(entités actives bornées au critère composite, fiches retenues, matrice) injecté dans le bloc
d'arc de l'arc suivant (invariant 8), plafond de résumé d'œuvre **proportionnel**
(`WORK_SUMMARY_CHARS_PER_ARC`), repli `bound_summary` **mesuré** (`FoldOutcome.dropped_chars` →
`PrepassResult.summary_chars_dropped`). **D-8** : noyau composite (`ENTITY_TYPE_WEIGHTS`, priorité
`role == protagonist` — `entities.role` réduit au pré-passe, migration `0026`), lignes avec alias
et stratégie (les refs `core` digèrent la ligne rendue), budget de préfixe `PREFIX_BUDGET_TOKENS`
avec dégradation déterministe (noyau périphérique d'abord, puis résumés) et **notes visibles**.
**F-8 première clause (tirée de J7)** : le repli sur la source de la continuité est étiqueté
`(source non traduite)` (`window_tail`/`last_translated` portent `(id, texte, traduit)`).
`CONTEXT_RENDER_VERSION` → 5. *Doctrine* : l'état de fin d'arc n'a **pas** de migration — dérivé
de la bible (source unique, invariant 3), sa ref `arc_state` digère le texte rendu (invariant 6
exact, sans sur-invalidation ; idem `gv`/`ao`) — le créneau « migration J6 » du tableau §8 est
consommé par `niveau`/`role` (`0026`). La seconde clause de F-8 (omettre le verbatim au premier
passe) reste à J7 ; D-9 est livré séparément (note ci-dessous).

*Note de livraison (D-9, 05/11) :* la **découverte delta d'entités** est en place. Deux canaux :
(1) **locuteurs de la scène** — les `speakers[].entity` non triviaux sont collectés pendant la
traduction et la couture (`ChapterResult.delta_speakers` ; le rendu de surface des locuteurs non
rattachés viendra avec F-2) ; (2) **balayage d'extraction delta** — un appel `extractor` léger par
chapitre du lot (`prompts/{version}/delta-extract.md`, schéma miroir `delta-extract.json` ↔
`DeltaExtraction`, idempotent par clé d'idempotence, température 0), diffé contre les formes
connues (`prepass.delta.candidate_entities`, clés compactes). **Sémantique** : append-only
(`auteur="delta"` en `version` 1 — jamais de saut du `bible_version` agrégé, donc aucune stale
fantôme), daté par **balayage du texte source** (`form_usage` — même appariement que la détection
de présence : l'anti-spoiler est exact), aucune décision écrite (non décidée jusqu'au `namer`),
aucune fusion de variantes (comme le reliquat du pré-passe). **Protection** : entités et alias
`delta` survivent à toute re-dérivation (`persist_entities` : élagage et `protected_forms`, même
régime que `inherited`). **Orchestration** : `run_delta_phase` à chaque frontière de lot du
`BookWorkflow` (« entre deux lots et en fin de run » — le balayage de chaque lot s'exécute à sa
frontière, dernière comprise ; les arcs d'un lot partent de la même version) et en fin de run
local (un seul lot) — puis `invalidate_stale` ne marque que les fenêtres dont le texte contient la
nouvelle forme. **Sans migration** (la provenance tient dans la colonne `auteur` existante) ;
`CONTEXT_RENDER_VERSION` inchangé (aucun libellé ni constante de rendu touchés). Bilan visible :
`DeltaPhaseResult` (échecs de balayage annoncés, jamais bloquants — A-8), `BookSummary.delta_entities`,
`TranslationResult.delta_new_entities`. **Écarts assumés** : (a) aucune fusion de variantes — une
forme non résolue devient sa propre entité (arbitrage ultérieur par le `namer`/les outils de
fusion ; doctrine « jamais de fusion automatique ») ; (b) le canal scène ne vaut que les formes
réellement émises par l'analyste — leur rendu pour les locuteurs non rattachés est F-2 (J7) ;
(c) les scènes des fenêtres sautées (rejeu idempotent) ne sont pas revues — le balayage couvre les
chapitres, pas les scènes.

### J7 — Lot F : prompts, scène, réparation *(campagne 2)*

À mesurer par ablation **une sous-étape à la fois** pour pouvoir attribuer les gains.

- **F-1** `translate.md` + `translate-constraints.md` : blocs paramétrés par profil (arbitrage
  fidélité/naturalité, voix et temps, dialogues via `TypographyProfile`, onomatopées, idiomes
  « adapter vs gloser selon `intent` », humour, poésie, messages système, pensées, titres et segments
  courts, répétitions voulues, genre/pronoms) ; `__DIALOGUE_RULES__`, `__IDIOM_RULES__`,
  `__NARRATIVE_TENSE__` renseignés par le profil. — **livré le 05/11** (note ci-dessous).
- **F-2** consigne explicite sur `intent` preserve/adapt/gloss et politesse par locuteur ;
  `Speaker.politeness` énuméré, aligné sur la matrice d'appel ; `speakers[].entity` inconnus →
  candidats du delta (D-9). — **livré le 05/11 soir** (note ci-dessous).
- **F-4** `scene_prefix` inclut au moins `voice`/`tense` ; retirer « Pas de guide de style ».
  — **livré le 05/11 soir** (note ci-dessous).
- **F-5** `build_repair_messages` : préfixe stable, scène, continuité, **voisinage** (±2 segments
  avec leur traduction courante) ; `retranslate_segments` : « autre formulation, même fidélité »
  plutôt que `issues=[]`. — **livré le 06/11** (note ci-dessous).
- **F-6** un défaut sans `segment_ids` n'entraîne plus la réparation de la fenêtre entière :
  attribution déterministe au segment le plus probable ou `warning`. — **livré le 06/11**
  (note ci-dessous).
- **F-8** le bloc continuité **étiquette** « source non traduite » quand N-1 est absent (ou omet
  le verbatim au premier passage) ; l'état de fin d'arc (D-7) amorce l'arc.
  — **livré le 06/11** (note ci-dessous).
- **F-9** `is_hard_window` : escalade **proportionnelle** (part de segments `poem`/`system`) ;
  `scene.risk_segments` peut escalader la passe initiale par un second appel ciblé ; heuristiques
  `POEM`/`SYSTEM` déplacées en règles de profil (`SegmentRules`) ; température **par rôle**
  (`RoleConfig`, vérifiée avec le mode de thinking). La sonde `hard_window_rate` est adaptée.
  — **livré le 06/11** (note ci-dessous).
- **F-10** `PolitenessRules` étendu aux profils T-V morphologiques (es, de, it, ru, pt) ; rendu
  « MATRICE D'APPEL » et marqueurs lus du profil **cible** ; plus de « tu/vous » en dur dans
  `pipeline.py`. — **livré le 06/11** (note ci-dessous).

*Note de livraison (F-1, 05/11) :* le **fragment de contraintes partagé**
(`prompts/{version}/translate-constraints.md`, inclus par `translate.md` **et** `repair.md` —
R7/F2 : la réparation suit les mêmes règles) porte désormais douze **blocs de règles par sujet**,
remplis par le profil **cible** au formatage (`pipeline._format_prompt_text` →
`languages.translate_rule_blocks`) : `__FIDELITY_RULES__` (arbitrage fidélité/naturalité),
`__NARRATIVE_TENSE__` (voix et temps), `__DIALOGUE_RULES__`, `__ONOMATOPOEIA_RULES__`,
`__IDIOM_RULES__` (« adapter vs gloser selon `intent` » — le bloc parle `preserve`/`adapt`/
`gloss`, le vocabulaire de `SceneReference.intent`), `__HUMOR_RULES__`, `__POETRY_RULES__`,
`__SYSTEM_RULES__`, `__THOUGHTS_RULES__`, `__TITLE_RULES__`, `__REPETITION_RULES__`,
`__GENDER_RULES__`. **Dérivés du profil** (jamais dupliqués en texte) : les dialogues lisent
`TypographyProfile.dialogue_style` (guillemets `« … »` / `“ … ”` / `「…」` selon la cible, ou
tiret cadratin pour les cibles rayées es/ru ; les cibles guillemetées sortent en guillemets
droits neutres, la typographie étant appliquée en post-traitement, et une cible d'identité n'a
aucun post-traitement) et le genre lit `has_grammatical_gender`
(la règle d'accord pronoms/déterminants/participes n'existe que pour une cible à genre
grammatical). **Écrits par sujet** : `TranslateRules` (champs avec défauts génériques valides
pour toute cible, champ vide = bloc retiré) ; le profil de référence `fr` surcharge
`narrative_tense` (narration aux temps du passé — le chinois ne marque pas le temps : la cible
fixe le temps du récit, le guide de style prime s'il fixe voix et temps). Les blocs ne
dépendent que de la **cible** (jamais du source). **Invalidation** : sans migration ni montée de
`CONTEXT_RENDER_VERSION` — les blocs vivent dans le **prompt**, couverts par `prompt_fingerprint`
(invariant 6 : toute édition de `TranslateRules` ou du fragment re-clé traduction/réparation ;
`production_prompt_fingerprints` voit les mêmes textes formatés). Écart assumé : les sujets non
encore outillés côté scene/segment (pensées, messages système) ne sont pas distingués par
`SegmentType` — le bloc reste générique tant que le typage ne les expose pas (F-9). Tests :
`tests/unit/test_translate_rules.py` (miroir jetons ↔ blocs, dérivation typographie/genre,
surcharge fr, pas de jeton nu vers le LLM pour tout profil, v1–v4 figés).

*Note de livraison (F-2, 05/11 soir) :* la **lecture de la scène** est contraignante (T2).
Trois volets. (1) **Consignes** : le fragment partagé `translate-constraints.md` (R7/F2 :
traduction **et** réparation) porte la consigne de lecture du bloc ANALYSE DE SCÈNE —
l'intention `intent` de chaque référence est contraignante (`preserve` conserver la forme
source, `adapt` transposer dans la culture cible, `gloss` rendre avec une glose brève ;
vocabulaire exact de `SceneReference.intent`) et le registre de chaque réplique suit la
**politesse par locuteur** (la matrice d'appel fournie prime) ; `scene.md` décrit le même
vocabulaire côté analyste. (2) **`Speaker.politeness` énuméré** : `Literal` aligné sur le
vocabulaire de la matrice d'appel — formes T-V canoniques `tu`/`vous` et niveaux
`familier`/`neutre`/`respectueux`/`honorifique`, repli `unknown` (jamais une décision) — le
schéma strict envoyé au modèle porte l'énumération (décodeur guidé), et la sortie structurée
refuse le texte libre hors vocabulaire. (3) **Locuteurs non rattachés → candidats delta** :
`Speaker.entity` porte la **forme de surface** lue dans la source quand le locuteur ne se
rattache à aucun alias (`unknown` seulement si aucune forme n'est lisible) ; ces surfaces
sont captées par le canal scène de D-9 (`speaker_observations` → `candidate_entities`),
fermant l'écart (b) de la note D-9. *Invalidation* : sans migration ni montée de
`CONTEXT_RENDER_VERSION` — `scene.md` et le fragment vivent dans les prompts, couverts par
`prompt_fingerprint` (`scene_key` inclut l'empreinte de contenu de `scene.md` : toute
édition en place re-joue l'analyse ; `production_prompt_fingerprints` voit les mêmes textes
formatés). Tests : `tests/unit/test_scene_reading.py` — vocabulaire de politesse
accepté/refusé, énumération dans le schéma strict, consignes présentes dans `scene.md` et le
fragment partagé (rendues dans `translate.md` **et** `repair.md`), surface non rattachée →
candidat delta.

*Note de livraison (F-4, 05/11 soir) :* l'analyste reçoit **voix et temps du récit** (T4). Le
préfixe-scène porte désormais un extrait « VOIX ET TEMPS DU RÉCIT » (facettes `voice`/`tense`
du guide de style — « au moins voice/tense »), en tête du préfixe à la place du guide complet :
le guide reste réservé au traducteur et au juge (R12/F10 préservé pour le reste — les ~1 370 tok
mesurés inutiles côté analyse le restent), et la mention « Pas de guide de style » est retirée de
`scene.md`. *Cadrage des clés* : le `scene_payload` porte l'**empreinte de contenu** du bloc
rendu (`vt`, même régime que les citations hachées) — une retouche de `voice`/`tense` re-paie
l'analyse (le message de scène change), une retouche des autres facettes du guide non (message
identique, R12/F10 : l'optimisation « pas de re-paiement pour un message identique » est
préservée). `CONTEXT_RENDER_VERSION` **5 → 6** (F-4) : les changements de rendu de la campagne 2
montent **cumulativement** dans cette version — F-8 ne montera pas à 7 (la re-traduction est
groupée en fin de campagne 2, aucun changement intermédiaire n'a besoin d'une clé distincte).
Tests : `tests/unit/test_context_render.py` (extrait voix/temps rendu ou omis, couverture `vt`,
facettes hors message stables), `tests/unit/test_scene.py` (message de scène, clé de scène sur
retouche voix/temps).

*Note de livraison (F-5, 06/11) :* la **tentative guidée** porte le cadre complet de la passe de
traduction (T5). (1) **Message** : `build_repair_messages` injecte l'**analyse de scène** (le même
bloc `scene_to_text` que la traduction, après la continuité) et étend le **voisinage à ±2
segments** avec leur traduction courante (« ne pas modifier ») — préfixe stable, arc, entités et
continuité étaient déjà en place (v2). (2) **But** : `goal="reformulate"` pour
`retranslate_segments` (W4) — « autre formulation, même fidélité » au lieu de « Corrige
UNIQUEMENT les segments listés » ; `goal="repair"` (défaut) conserve la correction pour les rondes
QA et la seconde chance. (3) **Clés (invariant 6)** : `ATTEMPT_MESSAGE_VERSION` **2 → 3** ; le
matériel de `_attempt_key` porte désormais `goal:{…}` et l'**empreinte de contenu du bloc scène
rendu** (`_scene_block_fingerprint`, même régime que `judge_key`/B-7) — corriger et reformuler
sont deux demandes, deux analyses de scène sont deux messages : jamais un rejeu. (4) **Câblage** :
la boucle QA et la seconde chance passent leur scène (déjà en main) ; `retranslate_segments`
appelle `analyze_scene` (rejoué du cache `scene_key` — zéro appel LLM quand la fenêtre l'a déjà
produite) et branche la scène sur son QA de publication (déterministes + juge, y compris le
re-juge) — `judge_key` couvre le bloc scène, aucun trou invariant 6. *Compteurs* : le flux W4
compte un appel `analyst` de plus dans les tests (`test_review.py`, mis à jour et documenté) —
en production il est rejoué du cache pour une fenêtre déjà traduite. *Décision (02/12, invariant 6)* :
les traductions voisines rendues dans le message entrent dans la clé de tentative — empreinte
stable des IDs voisins effectivement injectés et du hash de leur texte rendu
(`_neighbor_fingerprint`, voisinage ±2, segment fautif exclu), jamais le texte brut. Une retouche
d'un voisin rejoue la tentative ; un segment hors voisinage (ou d'un autre chapitre) ne la rejoue
pas. Re-key assumé : les tentatives existantes produites sans cette empreinte ne sont plus servies. Tests : `tests/unit/test_repair_frame.py` (bloc scène
ordonné/omis, voisinage ±2 et ses bornes, segment fautif jamais voisin, buts `repair` /
`reformulate`, matériel de clé `goal` + scène) ; mises à jour : `test_translation_pipeline.py`
(matériel de clé étendu), `test_review.py` (compteurs d'appels).

*Note de livraison (F-6, 06/11) :* la réparation est **locale** (T6). `qa/routing.repair_targets`
remplace le repli « défaut global → réparer la fenêtre » de la boucle QA : les défauts
**localisés** nomment leurs segments (inchangé) ; un défaut **sans segment** (issue du juge sans
ID valide, contrôle global sans suspect nommé) n'élargit plus la cible à la fenêtre — sans aucun
signal localisé, il s'attribue aux **locus probables** déterministes, les segments à risque de
l'analyse de scène présents dans la fenêtre (déclarés avant traduction ; l'attribution ne relance
jamais un appel LLM) ; sans locus, le défaut dégrade en `warning` : aucune réparation, la fenêtre
se publie `flagged` avec son score (jamais de réécriture systématique — invariant 5).
*Décisions tranchées* : (a) « le segment le plus probable » = les segments à risque de la scène
(seule probabilité déterministe déjà disponible, déclarée à date par l'analyste) ; (b) un signal
localisé suffit et n'élargit **jamais** aux locus ; (c) un `minor` seul ne cible jamais
(graduation B-6) ; (d) `_sc_targets` (seconde chance) et le flaguage `segment_statuses` (B-3 :
verdict non localisable → fenêtre entière flaggée) restent **inchangés** — B-3 porte sur les
statuts de publication, pas sur le ciblage de réparation, et son repli fenêtre entière est
quasi injoignable ; la tension F-6/B-3 sur la seconde chance reste à trancher si la campagne 2 la
révèle. Tests : `tests/unit/test_repair_targets.py` (cibles localisées, attribution aux locus et
ordre de fenêtre, warning sans locus, `minor` seul) et `test_translation_pipeline.py` (défaut
persistant non localisé → deux rondes ciblant le seul locus, voisins en lecture seule, jamais la
fenêtre ; sans locus → `repair_attempts == 0`, publication `flagged`).

*Note de livraison (F-8, 06/11) :* la **continuité** est complète (T7). La clause 1 (étiquette
« source non traduite ») et l'amorce d'arc par l'état de fin d'arc D-7 étaient livrées avec J6 ;
la **clause 2** arrive ici : au **premier passage** — aucun segment du voisinage n'est encore
traduit (N-1 en cours, arcs parallèles) — la section « Dernières lignes traduites (verbatim) »
est **omise entièrement** : du source nu n'aide pas la continuité de style et n'a rien à faire
dans un bloc « traduit ». Le cas **mixte** (voisinage partiellement traduit) reste affiché, repli
étiqueté `(source non traduite)` : les deux clauses coexistent, jamais un repli présenté comme
une traduction (invariant 3). *Décision tranchée* : « premier passage » = l'état où rien n'est
encore traduit avant la fenêtre — le seul découpage où les deux clauses du plan restent vivantes
(l'étiquette de la clause 1 ne peut pas disparaître). *Doctrine de version* : changement de
rendu, mais `CONTEXT_RENDER_VERSION` reste à **6** (montées cumulatives campagne 2, note F-4 :
la re-traduction est groupée en fin de campagne — aucun corpus à l'échelle n'est encore traduit,
la montée F-4 invalide déjà tout). Tests : `tests/unit/test_assembler.py` (omission au premier
passage ; étiquetage du mélange inchangé) ; l'amorce D-7 reste épingle par
`tests/unit/test_arc_end_state.py`.

*Note de livraison (F-9, 06/11) :* quatre volets, un commit par volet pour l'ablation. (1) **Escalade
proportionnelle** : `hard_segment_share` remplace le signal « un segment suffit » ; une fenêtre est
difficile à partir de `HARD_WINDOW_SHARE` = 0,2 de segments `poem`/`system` (seuil pré-enregistré,
§6.3), et escalade de **deux crans** (sommet de l'échelle du rôle) à partir de 0,5 ; une note de
risque localisée vaut toujours un cran. `escalate_effort` gagne `steps` ; la sonde
`hard_window_rate` suit la règle de production et compte le signal isolé supprimé (`below_share`).
(2) **Risques de scène** : l'analyse arrive après l'assemblage du contexte, donc le spec escaladé ne
peut pas entrer dans le `context_hash` de la passe initiale — les segments à risque sont re-traduits
par un **second appel ciblé** (`goal="reformulate"`, namespace de clé `scene_risk`) avant la QA, avec
la provenance réelle du texte publié (`repaired_rows` : spec escaladé et clé de ligne). (3) **Typage
par profil** : `SegmentRules.poem_max_chars` porte la dernière heuristique restée en dur (longueur
d'une ligne de poésie) ; le profil décide du typage, le code générique ne connaît aucun motif de
script. (4) **Température par rôle** : `RoleConfig.temperature` (nullable) et
`llm_roles.temperature` (migration 0027) ; `DEFAULT_ROLE_TEMPERATURES` fixe le traducteur et la
seconde chance à 0,2 (comportement historique), les autres rôles restent à 0,0 ; une valeur réglée
entre dans le `spec` (invariant 6), et `llm.client._request_temperature` conserve la garde des
modèles raisonnants (température forcée à 1 tant que la pensée est active). Édition webui (champ
« Température », aperçu d'impact, retrait = défaut du rôle). *Invalidation* : les `spec` des rôles de
traduction gagnent `temp:0.2` et l'escalade change de crans sur certaines fenêtres — corpus à
re-traiter, groupé en fin de campagne 2 comme les changements de rendu ; `CONTEXT_RENDER_VERSION`
reste à **6** (aucun `_block_*` modifié). Tests : `test_assembler.py`, `test_roles.py`,
`test_probes.py`, `test_repair_frame.py`, `test_translation_pipeline.py`, `test_segmenter.py`,
`test_config_store.py`, `test_llm_client.py`, `test_llm_config.py`.

*Note de livraison (F-10, 06/11) :* les profils T-V morphologiques portaient déjà leurs marqueurs
(E-6, `_DE/ES/IT/PT/RU_TU_RE` et `_VOUS_RE`, `ko` inclus) ; le restant était le **rendu**. Le bloc
`__POLITENESS_RULES__` (inclus par `translate.md` et `repair.md`) devient `# - MATRICE D'APPEL
(<langue cible>)` : les rôles sont itérés sur `PolitenessRules.markers`, les formes affichées lues
dans `PolitenessRules.forms` (défaut : l'étiquette canonique), et l'étiquette canonique n'est
rappelée entre parenthèses que si la forme affichée en diffère (`de` : « du » (tu) / « Sie »
(vous)). Un profil sans distinction T-V (`en`, `zh`, `ja`, `other`) retire le jeton ; `pipeline.py`
ne contient plus aucune paire de formes en dur. Les marqueurs de QA/audit lisaient déjà le profil
cible (F-2/E-6), le prompt d'extraction aussi (`__T_V_LABELS__`). *Invalidation* : le texte du
prompt change → `prompt_fingerprint` nouveau, re-traduction groupée en fin de campagne 2 avec
F-8/F-9 ; `CONTEXT_RENDER_VERSION` reste **6** (aucun `_block_*` modifié). Tests :
`test_prompt_formatting.py` (rendu de/es/it/pt/ru/ko, retrait hors T-V), `test_repair_messages.py`.

### J8 — Lot G : audit, dérive, boucle fermée *(terminé le 06/11 : G-1 → G-4 livrés)*

- **G-1** audit → `AuditFinding.segment_id` → `invalidate_stale` ciblé → `retranslate_segments` →
  ré-audit ; `audit_max_rounds` = 2, arrêt si les écarts ne baissent plus ; budget agrégé avec les
  coutures (A-5) ; résultats **persistés** (table `audit_findings` : round, type, segment, statut).
  **Ferme l'écart connu sur l'invariant 8.**
- **G-2** audit de **dérive stylistique** : statistiques stylométriques déterministes par arc et
  chapitre (longueur de phrase, taux de dialogue, ratio source/cible, richesse lexicale,
  ponctuation) comparées arc à arc (z-score borné) + audit LLM échantillonné (fin de l'arc N-1,
  début de l'arc N + guide de style → verdict de ton/registre) ; seuils fixés avant mesure ;
  `AuditFinding(type="style_drift")`. Subsume l'ancien « seuil de péremption » de C3.3.
- **G-3** audit tu/vous et noms alignés sur les règles **à date** et **par segment** (même fonction
  que le prompt et la QA).
- **G-4** seuls les écarts `blocking` rouvrent une traduction ; les `warning` sont rapportés.

*Note de livraison (G-1, 06/11) :* `factory/audit/closed_loop.py` exécute la boucle
`audit_work` → cibles `blocking` portées par un `segment_id` → `retranslate_segments` →
ré-audit. `AuditFinding.severity` (G-4) est dérivée du type : `term_variant`/`tu_vous`
sont `blocking`, `new_entity` reste `warning` (une re-traduction ne décide pas un terme) ;
un `blocking` sans segment (tu/vous agrégé) est rapporté tant que G-3 ne le localise pas.
L'invalidation est **par segment** (`audit/invalidation.mark_segments_stale`, appelée par
`retranslate_segments(invalidate=True)` juste avant la publication) : le groupe `F-7`
garde son hash, seules les lignes ciblées passent `stale`, le chapitre n'est jamais
invalidé en bloc. `Settings.audit_max_rounds` (2, pré-enregistré §6.3 ; 0 = correction
désactivée, l'audit stylistique G-2 restant actif) borne les rondes ; la boucle s'arrête dès que
le nombre d'écarts `blocking` ne baisse plus (`stop_reason`
`clean|reported|max_rounds|no_progress|disabled` — `reported` signale un `blocking` non localisé,
ex. tu/vous agrégé en attente de G-3). Chaque ronde est persistée dans `audit_findings`
(migration `0028` : `round`, `kind`, `severity`, `entity_id`, `segment_id`, `details`, `status`
∈ `open|reported|repaired|remaining`). Les appels de correction portent le run
`audit-{work_id}`, agrégé au budget avec `translate-`/`seam-` (A-5) et au coût par œuvre de la
webui. L'audit n'étant plus en lecture seule, `STAGE_CONFLICTS["audit"]` le verrouille comme
`translate`. Tests : `test_arc_audit.py` (gravité/cibles), `test_m4.py` (correction effective et
arrêt sans progrès), `test_rename.py` (matrice de verrous), chemin Temporal inchangé
(`arc_audit_activity` appelle la même boucle).

*Note de livraison (G-2, 06/11) :* l'audit se complète de deux étages dans
`factory/audit/style.py`. (1) **Déterministe** : par chapitre puis par arc, longueur moyenne de
phrase, part de dialogue, ratio cible/source, richesse lexicale (Herdan) et densité de
ponctuation, avec une tokenisation par profil cible (`space_aware` : mots ; CJK : caractères).
Les arcs sont comparés par z-score **borné** (|z| ≤ 3, `style_drift_z` = 2,5,
`style_drift_min_arcs` = 3) ; un `AuditFinding(kind="style_drift")` `warning` est émis par arc
dérivant, sans `segment_id` — une dérive s'instruit (guide de style, décision éditoriale), elle
ne se re-traduit pas automatiquement (G-4). Un outlier unique n'atteint 2,5 qu'à partir de 8 arcs
mesurés (z = √(n-1)) ; en dessous, l'étage LLM reste le seul signal. (2) **LLM échantillonné** :
aux frontières d'arcs (fin N-1 / début N), le rôle `analyst` compare les extraits traduits au
guide de style et rend un verdict structuré (`drift`, `severity`, `observations`, `confidence`) ;
l'échantillonnage est déterministe et borné (`style_audit_max_pairs` = 8, `_segments` = 3,
`_min_chars` = 200). La clé d'idempotence porte l'empreinte du prompt
(`prompts/v5/style_audit.md`), la version du guide, le modèle et les IDs/hashes des extraits
(invariant 6) ; le run reste `audit-{work_id}` (budget A-5). `audit_work` reste une **lecture**
(la vue d'audit de la webui ne déclenche aucun appel LLM) ; l'étage LLM vit dans
`run_audit_correction` et se coupe par `style_audit_enabled=False` (les scénarios d'orchestration
qui comptent les appels le désactivent). Les verdicts LLM sont des `warning` persistés en ronde 0
(`audit_findings`) et ne rouvrent aucune traduction. Tests : `test_style_audit.py` (métriques,
z-score, échantillonnage, clés, déterminisme), `test_m4.py` (verdict LLM = warning persisté,
aucune re-traduction). Ajouter le prompt d'audit ne touche aucun prompt de traduction :
`CONTEXT_RENDER_VERSION` reste 6 et aucune invalidation n'est requise.

*Mesure (02/12/2026, `eval/style-drift-interval`) :* wpilot et wwitness sont
mono-arc (1 arc chacun) ; l'intervalle de production (frontieres d'arcs) est donc
inerte (`style_drift_min_arcs` = 3) : 0 echantillon, 0 appel LLM, aucun z-score.
Mesure auxiliaire par chapitre, memes bornes (8/3/200) : wpilot n = 20,
max |z| = 2,455488 (dialogue, ch. 6), 0 derive ; wwitness n = 3,
max |z| = 1,410601, 0 derive. Audit LLM echantillonne (role `analyst`,
`prompts/v5/style_audit.md`, `xiaomi/mimo-v2.6-pro`, thinking on) : 10 appels,
0,0113135598 USD, 2 verdicts `minor` (wpilot ch. 14->15, confiance 0,55 ;
wwitness ch. 1->2, confiance 0,72) en `warning`, sans re-traduction. Limite :
l'intervalle arc n'est pas exerce sur ces corpus mono-arc ; la mesure chapitre
reutilise le prompt de frontiere d'arc et ne vaut pas validation de l'intervalle
de production. Artefacts : `artifacts/style-drift/2026-12-02.json` (hors git).

*Note de livraison (G-3, 06/11) :* l'audit est désormais **daté** et **localisé par segment**.
`audit_work` construit, par chapitre, le même contexte que l'assemblage
(`_present_entities_at_date` → entités révélées, alias visibles, `alias_of` daté) et la même
carte de décisions (`_decision_by_entity` → `valid_from_chapter`/`valid_to_chapter`, version la
plus haute) ; ces filtres sont passés aux contrôles. `check_term_variants` ne juge plus une
entité avec une décision future ou un alias non révélé (fini les faux écarts sur les noms à
date) ; `check_new_entities` ne signale une entité qu'à partir de sa révélation et porte le
`segment_id` de première apparition (warning, jamais de réouverture). `check_tu_vous` applique
la matrice d'appel **en vigueur au chapitre** (`_address_rules_a_date`, la fonction du prompt et
de la QA) et le prédicat de violation de la QA (`_tu_vous_violates`) ; chaque segment fautif
devient un signalement `blocking` avec `segment_id` (rouvrable par G-1), au lieu d'un agrégat
sans cible. L'audit n'a pas l'analyse de scène : une règle n'est appliquée qu'aux segments où
les deux entités du couple sont détectées (jamais à tout le chapitre), ce qui borne les faux
positifs sans attribution fine. Tests : `test_arc_audit.py` (décision à date, alias non révélé,
règle datée, localisation par segment), `test_m4.py` (boucle fermée : un écart `tu/vous` ciblé
est re-traduit puis disparaît, ronde `repaired` persistée).

*Note de livraison (G-4, 06/11) :* la sélection est centralisée dans
`factory/audit/findings.py` (`FINDING_SEVERITY`) : `term_variant`/`tu_vous` = `blocking`,
`new_entity`/`style_drift` = `warning`, **type inconnu = `warning`**. `AuditResult.blocking_targets`
ne retient que les `blocking` porteurs d'un `segment_id` ; un `blocking` sans segment (agrégat)
reste rapporté (`stop_reason="reported"`). La boucle ne re-traduit donc jamais un `new_entity` ni
une dérive stylistique. Ajouter un futur type `blocking` exige une entrée dans la map **et** un
test de sélection (la couverture est un test explicite, pas une convention implicite). Tests :
`test_arc_audit.py` (type inconnu = warning, jamais ciblé), `test_m4.py` (audit warning-only :
`new_entity` persisté `reported`, aucune re-traduction, `rounds=0`).

### J9 - SOTA avance : decisions tranchees sur donnees (ex-C3)

*Etat au 27/10/2026 conserve comme historique. **Decision du 02/12/2026** : les pistes sont
tranchees ci-dessous (deux tableaux, une par famille) et, pour les pistes retenues, ouvertes dans
les jalons J10 a J12. Aucune piste ne reste ouverte sans proprietaire ni critere d'entree. Cette
decision ne rouvre ni R1 (attestation post-migration `0004`, close NOT APPLICABLE ; voir la
note sur le libelle `J9/R1` dans `docs/CHECKLIST.md` section 10) ni le panel juge (D-J19 a D-J29, aucun juge
eligible ; D-J24 change la reference de calibration sans clore J9, D-J25 montre que
l'alignement de prompt n'est pas le correctif, D-J26 confirme le juge en avis
consultatif, D-J27 fixe cet avis consultatif comme etat de production cible, D-J28
clot la rubrique v7 comme negative pour l'eligibilite (echec ECE) mais positive pour le
design de severite, sans promotion en production, et D-J29 clot la calibration de
confiance post-hoc comme negative sans integration) ; les dependances juge /
relecture humaine sont nommees quand elles conditionnent une
entree. Le tableau de questions qui suit est un etat historique, pas une decision ; les decisions
sont les deux tableaux qui le suivent.*

**Etat 08/12/2026** : la revalidation v9 (`3d75408`, `docs/rapport-judge-revalidation-v9.md`)
est **INCONCLUSIVE** selon la regle gelee (precision `major+` 0,098 < 0,10 a 0,002 pres,
IC95 0,043-0,210 ; rappel 0,385 ; F1 0,156 ; 78/78 appels juge, 90 appels / 0,164568 USD) ;
aucun code, prompt, seuil ni production n'a change ; le juge reste consultatif (D-J27/D-J30)
et **J9/R1 restent ouverts**.

Ces pistes n'ont **aucun propriétaire ni critère d'entrée** aujourd'hui. Elles sont gelées jusqu'à ce
que J1–J2 donnent un taux de `flagged`, un coût et un kappa. Chacune est soit **intégrée à un
jalon**, soit **écartée par une décision écrite** :

| Piste | Question à trancher | Condition d'entrée |
|---|---|---|
| **Refine source-ancré** (ex-C3.1, `translation/refine.py`) | Compatible avec l'invariant 4 (« pas de passe styliste systématique ») ? Oui **seulement** pour fenêtres à enjeu, ancré sur la source, sortie structurée versionnée | MQM de base et part de segments `flagged` qui justifient le coût |
| **Exemplaires de style** (ex-C3.2) | 2–4 paires source→cible choisies par registre, **hors `context_hash`** ? | gain mesuré par ablation F-1 |
| **Métriques littéraires** (ex-C3.3) | littéralité/diversité, métrique QA-based, protocole BWS/ESA | corrélation humaine mesurée |
| **QE neuronale indépendante** (promise par `architecture.md` §8.2) | signal indépendant du LLM (famille COMET/MetricX à licence compatible) pour triage et pour dépister les régressions entre campagnes d'annotation | jeu annoté dev pour valider avant tout routage |
| **Multi-candidats** (best-of-N, sélection QE/MBR) sur fenêtres difficiles | remplace-t-il la seconde chance unique ? coût ? | taux de fenêtres résistantes à la réparation |
| **Enrichissement fin d'arc des fiches** (ex-C3.4) | **fusionné** avec D-9/D-5/D-7 | — |
| **Série hors MVP** : audit de dérive inter-ouvrages, contexte série dans `extract`, vue groupée, export de glossaire marquant l'hérité | extension de G-2 / D-6 | après G |

#### Decisions R&D du 02/12/2026 (famille qualite)

| Piste | Decision | Jalon / ordre | Prerequis | Raison et consequence |
|---|---|---|---|---|
| **QE neuronale independante** | **Integrer** comme instrument de triage et de detection de regression, jamais comme routage avant validation | **J10 / QE-1** | Jeu annote J1 (100 segments zh->fr, dev 39 / test 61) ; modele COMET/MetricX a licence compatible, independant du LLM ; relecture humaine du jeu souhaitable (D-J4 conserve le proxy comme reference) | Mesure de correlation avec les labels pre-enregistree. Sans correlation au-dessus du seuil, l'instrument reste un rapport et ne route rien. Aucun impact sur `context_hash`, les cles d'idempotence ou l'invalidation. |
| **Exemplaires de style** | **Integrer** sous condition d'ablation | **J11 / ST-1** | F-1 livre (05/11) ; 30 a 60 segments apparies ; effet minimal detectable annonce avant campagne | 2 a 4 paires par registre, choix deterministe par registre et `segment_id`. Si rendus, ils entrent dans `context_hash` et le prefixe stable (invariant 6), sans exception. Sans gain au-dessus de l'effet minimal, la piste est arretee et le prompt reste inchange. |
| **Refine source-ancre** | **Rejeter** | Aucun (rejetee) | Aucun (rejetee) | F-5 (J7) est deja une reparation ciblee ancree sur le contexte source et la traduction courante (scene, continuite, voisinage) et la seconde chance reste le seul generateur de candidat ; la mesure A/B du 02/12/2026 donne 0/23 fenetres au seuil et un gain brut +0,0097 (IC95 -0,0113..+0,0292). Consequence : `translation/refine.py` n'est pas cree ; toute demande future exige une nouvelle mesure et une nouvelle decision. Invariant 4 preserve. |
| **Multi-candidats** | **Rejeter** | Aucun (rejetee) | Aucun (rejetee) | Best-of-N multiplie le cout par N et exige un selecteur fiable ; la seconde chance unique n'a pas montre de gain mesurable et le selecteur QE n'est pas valide. Consequence : une seule seconde chance, desactivee par defaut ; reexamen seulement si J10 valide un selecteur et si le candidat seconde chance est requalifie strictement plus fort. |
| **Metriques litteraires** | **Rejeter** comme metrique QA/routage | Aucun (rejetee) | Aucun (rejetee) | G-2 couvre la derive stylistique en `warning` (stylometrie deterministe + verdict LLM echantillonne), sans re-traduction ; une correlation humaine BWS/ESA n'existe pas et n'est pas planifiee. Consequence : aucun seuil ni metrique de routage ; une recherche hors produit reste possible sans code. |

#### Decisions series du 02/12/2026 (famille series)

| Piste | Decision | Jalon / ordre | Prerequis | Raison et consequence |
|---|---|---|---|---|
| **Contexte serie dans `extract`** | **Integrer** | **J12 / S12.1** (ordre 1) | MVP series (P0-P5) ; nouvelle version de prompt (numero attribue a la livraison) + `prompt_fingerprint` ; rejeu de pre-passe des oeuvres affectees | Le resume de serie est deja lu a travers (P3). L'ajout change l'entree d'extraction : invalidation des artefacts dependants avec apercu d'impact, jamais de re-traduction automatique (invariant 6). |
| **Export de glossaire herite** | **Integrer** | **J12 / S12.2** (ordre 2, parallelisable avec S12.3) | Provenance `inherited` (`auteur`, `origin_work_id`/`origin_ref_id`) deja en base ; schema d'export par profil | Export seulement : marque chaque entree heritee et son oeuvre d'origine ; aucun impact sur les hashes ni sur la traduction. |
| **Vue groupee** | **Integrer** | **J12 / S12.3** (ordre 3, parallelisable avec S12.2) | Relations series + webui series (MVP) | Vue agregee en lecture seule (oeuvres, bible heritee, avancement) ; aucun changement de pipeline ni de hash. |
| **Audit de derive inter-ouvrages** | **Integrer** | **J12 / S12.4** (ordre 4, apres S12.1-S12.3) | G-2 stable par oeuvre ; metriques alignees entre oeuvres ; relecture humaine ou juge qualifie (D-J21 : aucun juge eligible) | Verdict `warning` seulement, jamais de reouverture automatique. Sans juge qualifie, seules les metriques deterministes sont rapportees ; la dependance juge/relecture humaine est explicite. |

### J10 - Instrument de qualite independant *(ouvert par J9, gate sur donnees)*

- **Entree** : jeu annote J1 (100 segments zh->fr, dev 39 / test 61) ; modele QE a licence
  compatible et independant du LLM ; relecture humaine du jeu souhaitable (D-J4 conserve le proxy
  comme reference). Aucune entree ne depend d'un nouveau juge LLM : le panel D-J19 a D-J21 est clos
  sans juge eligible.
- **QE-1 (QE neuronale independante)** : integrer COMET/MetricX comme instrument de triage et de
  detection de regression entre campagnes, jamais comme routage avant validation. Mesure
  pre-enregistree : correlation avec les labels du jeu annote et effet minimal detectable ; sans
  correlation au-dessus du seuil, l'instrument reste un rapport. Aucun impact sur `context_hash`,
  les cles d'idempotence ou l'invalidation.
  **Etat 08/12/2026** : harnais de faisabilite livre (`5287002`, `eval/qe1/README.md`) ;
  MetricX-24-Hybrid-Large Apache-2.0 recommande (reference-free), COMETKiwi rejete
  (CC-BY-NC-SA-4.0). Le run neuronal a **ete execute** sur `ai` (MetricX-24-Hybrid-Large
  v2p6 bfloat16, GPU gfx1100 W7900, torch 2.9.1+rocm6.4 ; 60 segments / 26 fenetres,
  10 s, pic VRAM 2,54 Go) : `judge_any` Spearman 0,307 (IC95 0,110-0,501, p=0,020),
  AUC 0,693 ; `det_nonname_any` rho 0,084 (p=0,548), AUC 0,555 ; gate **atteint** ->
  `triage_candidate`. Base inchangee, aucun routage, seuil, juge ni prompt modifie.
  Preuve : `.kilo/reports/qe1-metricx-run.md` (gitignore), `docs/CHECKLIST.md` §21.
- **Hors perimetre** : multi-candidats et refine source-ancre (rejetes, tableau J9 ci-dessus).
- **Sortie** : rapport date, seuil pre-enregistre, verdict `integre` ou `rapport seul`.

### J11 - Style mesure *(ouvert par J9, conditionne par l'ablation)*

- **Entree** : F-1 livre (05/11) ; echantillon apparie de 30 a 60 segments par paire ; effet
  minimal detectable annonce avant campagne (plan section 7).
- **ST-1 (exemplaires de style)** : 2 a 4 paires source->cible par registre (dialogue, action,
  poesie, lore dense), choisies de facon deterministe par registre et `segment_id`, jamais par
  similarite vectorielle. Si un exemplaire est rendu au prompt, il entre dans `context_hash` et
  dans le prefixe stable : aucune exception a l'invariant 6. Le gain est mesure par ablation
  appariee ; sans gain au-dessus de l'effet minimal detectable, la piste est arretee et le prompt
  reste inchange.
- **Hors perimetre** : metriques litteraires (rejetees, tableau J9) ; G-2 reste la seule mesure de
  derive de style.
- **Sortie** : decision d'integration ou d'arret, version de prompt et empreinte, cout de
  l'ablation.

### J12 - Series completes *(ouvert par J9 ; MVP series du 21/10 comme prerequis)*

Ordre : S12.1, puis S12.2 et S12.3 en parallele, puis S12.4. Le jalon ne rouvre pas le MVP
(P0-P5) et n'ajoute aucune re-traduction automatique.

**Etat 08/12/2026** : S12.1 (`f913b3f`), S12.2 (`6c5ccd9`) et S12.3 (`3bfc4ef`) sont
livres ; S12.4 reste ouvert. Un run de traduction multi-arcs du corpus serie (`0c7d5d3`)
est borne par le budget : 9/20 chapitres, 476/1010 segments, 300 appels / 0,266955 USD
enregistres ; il estime 600-700 appels pour les 20 chapitres sous le protocole juge
renforce. Le resume anterieur y est tronque a 104-183 caracteres (contexte faible) ;
prompts inchanges. Ce defaut est corrige a `6476e82` (`PRIOR_MIN_CHARS = 1000`,
`truncate_head(..., min_chars=...)`, decision
`docs/decisions/2026-12-08-prior-summary-minimum.md`) : hashes non-serie et prequelle
inchanges, re-invalidation serie documentee. Un re-run avec le contexte corrige (branche
`feat/series-multiarc-final`, fusionnee en `dd59fa6`) atteint proprement le plafond de
500 appels (aucun 402) : 11/17 chapitres, 499 nouveaux segments, 500 appels / 0,309364 USD
enregistres ; resume anterieur a 1000 caracteres (w007 729/729), 5/6 `context_hash`
concordants (w007 perime par le plafond), 6/6 sans fuite. La continuation (copie isolee,
`--only-chapters 14,15,17,18,19,20`, `--max-calls 600 --max-usd 30`) finalise les 6
chapitres restants (w005 14-15, w006 17-18, w007 19-20 ; pas de w007 ch21), portant le
corpus a 20 chapitres : 383/383 segments acceptes ou flagges, 460 appels / 0,278638 USD
enregistres (0,542889 estimes), cumul base 1388 appels / 0,988994 USD ; blocs anterieurs
w005 1000/2465, w006 1000/3047, w007 729/729, hash match 3/3 en preuve et 8/8 par
chapitre, 0 fuite ; audits bornes (w005 `no_progress` 2, w006 `max_rounds` 1, w007
`no_progress` 5 bloquants restants), juge consultatif seulement. w001, traduit avant le
correctif, n'a pas de bloc anterieur. Preuves : `caff891`, `dd4c348`, `6476e82`,
`289bc32`, `dd59fa6`, `.kilo/reports/series-multiarc-complete.md`, `docs/CHECKLIST.md`
§21.

- **S12.1 - contexte serie dans `extract`** : le resume de serie (lu a travers, P3) entre dans
  l'entree d'extraction, dans une nouvelle version de prompt (numero attribue a la livraison) et
  sous `prompt_fingerprint`.
  Rejeu de pre-passe des oeuvres affectees avec apercu d'impact ; l'invalidation reste ciblee et
  n'entraine jamais de re-traduction automatique (invariant 6).
- **S12.2 - export de glossaire herite** : chaque entree heritee est marquee avec son oeuvre
  d'origine (`origin_work_id`/`origin_ref_id`) et son auteur `inherited` ; schema d'export par
  profil cible. Export seulement, sans impact sur les hashes.
- **S12.3 - vue groupee** : vue agregee en lecture seule (oeuvres, bible heritee, avancement) dans
  la webui ; aucun changement de pipeline ni de hash.
- **S12.4 - audit de derive inter-ouvrages** : etend G-2 a un ensemble d'oeuvres, en `warning`
  seulement, sans reouverture de segments. Prerequis : G-2 stable par oeuvre et metriques
  alignees ; le verdict LLM depend d'un juge qualifie ou d'une relecture humaine (D-J21 : aucun
  juge eligible). Sans cette dependance, seules les metriques deterministes sont rapportees.

---

## 6. Validation des hypothèses ◇

Une hypothèse n'est pas toujours testable de la même façon ; le plan la **classe** et dit ce qui ne
peut pas être automatisé.

| Classe | Ce qui prouve | Mécanisme | Où | Conclut |
|---|---|---|---|---|
| **P** propriété du code | propriété d'une fonction pure | test de propriété (Hypothesis, profil `ci` dérandomisé, `explore` hors CI) + cas dorés | `tests/unit/`, CI | un contre-exemple **prouve** un défaut ; son absence **lève le doute sur l'espace exploré** |
| **M** mesure sur corpus | un taux ou un effet | sonde déterministe **sans LLM** (`evaluation/probes.py`) | logique en CI sur corpus synthétique ; données réelles par `translate-factory probe …` | un nombre comparé à un seuil fixé avant |
| **J** jugement | avis humain ou modèle | jeu annoté + accord (kappa), `calibration.py` | commande dédiée, **hors CI** | un accord ; jamais une preuve seule |

### 6.1 Hypothèses et état

| # | Hypothèse | Classe | État |
|---|---|---|---|
| H1 | Idempotence NBSP/U+202F avant `»`, par profil | P | ✔ `V-2` (inventaire dérivé du registre) |
| H2 | Effet du plafond de 100 fusions | M | ✔ sonde `variant_cap` (`V-5`), adaptée au reliquat (J5) ; **reliquat = 0 à confirmer sur données réelles** |
| H3 | Fuite d'alias à date | P puis M | ◐ `V-4` teste le **filtre** ; la sémantique de **révélation** exige D-4 (test à étendre) |
| H4 | `context_hash` couvre tout ce que le prompt rend | P | ✔ `V-3` (exhaustivité par mutation + inventaire pydantic) |
| H5 | Faux positifs de `check_ratio` | M | ✘ **verdict `alert` avec données (27/10, `example/`, 20 chapitres zh→en)** : bornes par défaut 0,5–3,0 signalent **20/20** chapitres (ratio observé 4,20–4,84) ; bornes proposées (famille cjk) 4,21–4,84 (FP 10 % sur le proposé : artefact des quantiles 1/99 % sur n = 20). Confirme que `check_ratio` doit rester `warning` ; hors paire calibrée, les défauts génériques de famille sont explicitement non calibrés (`default`), jamais un blocage par paire ; **ne calibre pas zh→fr a cette date**. **Corrigé (B-9, 30/10)** : bornes de famille du script source + borne robuste par médiane de fenêtre + plancher de longueur — re-mesuré sur le même corpus : **0/20 FP**, verdict `ok` (sonde sur contrôle réel). **Mesure 02/12** : zh->fr **0/990 FP** segments wpilot et **1/143 (0,7 %)** wwitness, en->fr **0/20**, fr->en **0/20**, verdict `ok` partout (seuil FP <= 5 % par paire mesurée ; les bornes proposées restent une proposition). **Politique 03/12** : la calibration par paire est **optionnelle et adaptative** ; les paires non mesurées tournent en `default` (famille de scripts, warning) et l'estimation en ligne ne raffine qu'à partir de 30 segments mesurés ; `ja->fr` est une paire non calibrée, pas un blocage. Limites : mesure sur sorties machine publiées, pas référence humaine ; au niveau chapitre, zh->fr n'exerce que les bornes narration |
| H6 | Faux positifs de `check_tu_vous` | M | ✔ banc construit (`V-6`) ; taux réel = corpus |
| H7 | Part de `risks` qui escalade | M | ✔ sonde `hard_window_rate` ; **à adapter à F-9** |
| H8 | Biais de longueur du juge en selection | J | ◐ **mesure 02/12 (`V-9`, n = 60 paires zh->fr, wpilot + wwitness)** : sonde `judge_length_bias` = `alert` (p = 0,0048, r ajuste = -0,256, plus long note plus bas) ; test apparie du protocole : P(allongee > originale) = 13/60 = 0,217, 23/60 en sens inverse, 24 ex aequo, signe exact p = 0,132 (t apparie exact p = 0,052, permutation p = 0,052) -> **biais non confirme, reste ouvert** ; **juge substitue** `deepseek/deepseek-v4.1-flash-1017` (`thinking:off`) car `qwen/qwen3.8-flash` inutilisable (600-850 s/appel, erreurs repetees) ; prompt v5, 1 passe (production : 3) -> caveat ; echantillon effectif 39 wpilot / 21 wwitness (au lieu de 30/30) ; p de la sonde anti-conservateur en conception appariee (120 items issus de 60 paires traites comme independants) |
| H9 | Confiance auto-déclarée mal calibrée | J | ✘ **confirmé avec données (V-8, 30/10, jeu annoté zh→fr)** : ECE = 0,645 (dev, n = 39) / 0,627 (test, n = 61) vs seuil pré-enregistré ≤ 0,10 — la confiance survend : moyenne 0,71–0,74 dans la tranche [0,6, 0,8] pour 9–11 % de segments réellement acceptés par l'humain ; aucune ligne sous 0,6 (le juge ne doute jamais, `confidence` inutile en soi) |
| H10 | Fréquence de « Quoi? » émis | M | ✔ sonde `typography_delta` ; sans objet pour la correction (E-2 rend la typographie indépendante du modèle) |
| **H11** | FP/FN de `copy_of_source` / `target_script` / `target_language_id` | M | ✔ **V-13 : corpus latin->latin ferme (02/12, copie 0/25/50/100 %, detection 100 % / 0 %) ; mesure combinee 08/12 : `target_script` 0 FP/1010 negatifs et 0 FN/934 positifs fabriques reste `blocking`, `target_language_id` 1 FP/1010 et 0 FN/935 promu `blocking` conditionnel — `2cb05c8`, `7638ed4`** |
| **H12** | Détection des crédits de traducteur (E-5b) : précision/rappel | M | ● **V-14 (04/11) : verdict `ok`, précision = rappel = 1,0** — banc extraits minimaux versionnés + corpus réel `example/` (20/20, témoin « The translator nodded. » conservé) ; seuil 80 % de répétition confirmé (20/20 détecté, 2/20 non) |
| **H13** | Accords de genre (C-4) : banc contrastif construit (pronoms de sujet nul, participes) | M | ✔ **V-15** *(livré 05/11 : banc construit, précision = rappel = 100 % sur l'enveloppe ; promotion du contrôle en `blocking` à arbitrer après mesure sur réel)* |
| **H14** | Le désaccord inter-passes discrimine mieux que la confiance auto-déclarée | M/J | ✔ **confirmé faiblement, avec données (V-8, 30/10, jeu annoté zh→fr)** : exactitude balancée désaccord 0,514 (dev) / 0,537 (test) vs confiance 0,500 / 0,500 (aucune confiance < 0,6 → le discriminateur confiance ne signale rien) ; précision du désaccord = 1,0 mais rappel faible (0,03/0,07) — les deux discriminateurs sont pauvres, le désaccord est simplement le moins mauvais. Matière : votes V-8a (`issue_keys` par passe, périmètre segment) |
| **H15** | Précision de la passe de confirmation (confirmés vs jugement humain) | J | ◐ **mesuré 30/10 (B-8) : mécanisme quasi inexercé par ce jeu** — 0 défaut confirmé, 1 infirmé (dev, alignement 0,0) sur 100 segments annotés ; le plancher `critical` hors majorité et les escalades à minorité ne se déclenchent presque jamais (désaccord inter-passes rare) — pas de conclusion sur la précision, mesure à reprendre sur un jeu qui exerce la confirmation (re-juge renforcé, secondes chances) |

**Non automatisable en CI** (encadré, pas tranché) : H8, H9, H14 (corrélation à l'humain), H15, le
jeu annoté lui-même. Les encadrer (mesure reproductible, seuil fixé avant, `skipped` explicite) ne
les tranche pas.

### 6.2 Sondes : structure et exécution

- `ProbeResult` : `name`, `value`, `threshold`, `verdict ∈ ok | alert | skipped`, `n`, cas fautifs,
  version de sonde et de seuil. **Jamais `ok` sans données** (règle anti-faux-vert).
- **Niveau 1 — CI (chaque commit)** : classe P (profil `ci`), logique des sondes M sur corpus
  synthétiques, garde de transport stub (H8) ; secondes, 0 LLM, **bloquant**.
- **Niveau 2 — commande à la demande** : `probe variant-cap | hard-window-rate | typography-delta |
  ratio-calibration | tu-vous-rate | copy-of-source | credits` ; 0 LLM ; produit un rapport JSON
  `artifacts/probes/<work>/<date>.json` (version de sonde, de seuil, commit via
  `factory/provenance.py`) ; non bloquant.
- **Niveau 3 — hors CI, LLM réel** : `judge-length-bias` (perturbation « allongé sans changement de
  sens », `P(score_allongé > original)`, test binomial bilatéral, `p > 0,05` pour ne pas conclure à un
  biais, budget plafonné via `Budget`), calibration sur jeu annoté, `judge-agreement` corrélé à
  l'humain ; décision d'opérateur ; garde CI par **transport stub biaisé/neutre**.
- **Critère d'arrêt** d'un ◇ : retiré du plan (◇ → ✔ ou ✘) **seulement** quand son mécanisme a
  produit un verdict **avec données**.
- **V-10a** (livre 01/12) : CLI `probe` (0 LLM hors `judge-length-bias` reel) + rapports JSON
  uniformes `artifacts/probes/<work>/<date>.json` ; onze sous-commandes au 02/12 (V-9 ajoute
  `judge-length-bias`). **Garde de non-ecrasement (02/12)** : le writer refuse par defaut un
  rapport existant (erreur explicite nommant le chemin), `--force` le remplace, l'ecriture est
  atomique (fichier temporaire + `os.replace`, jamais de fichier partiel) et le contrat de
  chemin `artifacts/probes/<work>/<date>.json` reste inchange. **V-10b** (livre 02/12) : onglet "Sondes" de l'ecran
  Evaluation, endpoint `GET /api/works/{work_id}/probes` en lecture seule (rapports dates, plus
  recent d'abord, schema inconnu ignore) et tests associes.
- **Corpus de référence `example/`** : usage par hypothèse — H5 (quantiles zh→en au niveau
  **chapitre**, robuste a l'alignement ; un appariement par index est **faux** : 990 paragraphes zh pour 1033 paragraphes en (mesure V-12 du 02/12)),
  A5/H11 (négatifs réels), cas `Lake Rusty.`. Inutile pour H1/H3/H4/H6/H7. Un aligneur paragraphe
  (`V-12`) est **adopte** depuis le 02/12 pour l'evaluation par paragraphe : sur les 20 chapitres
  V-11, il aligne 990/990 segments source et 1033/1033 cibles (index : 95,8 % des cibles), detecte
  25,9 % de groupes non 1-1 et reduit l'ecart median de longueur de 13,1 % a 9,0 % pour un cout
  median de 9,9 ms/chapitre (`docs/decisions/2026-12-02-v12-aligner-decision.md`). Le cablage dans
  le pipeline de production reste hors perimetre.

### 6.3 Seuils : valeurs de départ pré-enregistrées (27/10/2026, complété 06/11/2026)

| Seuil | Valeur de départ | Où | Régime |
|---|---|---|---|
| Poids MQM | 25 / 5 / 1 / 0 | `Settings` (repli `routing.py`) -> `ThresholdSet` | calibrable (dev/test, §2.1) |
| `MQM_FAIL_THRESHOLD` | 10,0 | `Settings` (repli `routing.py`) | calibrable |
| `CONFIDENCE_THRESHOLD` | 0,6 | `Settings` (repli `routing.py`) | calibrable ; **non calibré** |
| `minor_issue_threshold` | 3 | `Settings` | pré-enregistré ; livré 01/12 |
| `second_chance_min_gain` | 0,05 | `Settings` | mesure le 02/12/2026 : 0/23 fenetre atteint 0,05 ; conserve |
| `generic_copy_of_source_ratio` | 90 (échelle rapidfuzz) | `Settings` | fixé par V-13 |
| `generic_ngram_min_repeats` | 3 | `Settings` | fixé par sonde |
| `generic_lingua_enabled` / `_min_confidence` | faux / 0,5 | `Settings` | fixé par V-13 |
| `naming_confidence_threshold` | 0,6 | `Settings` | fixé avant mesure ; critère d'acceptation §7 |
| `audit_max_rounds` | 2 | `Settings` (G-1) | pré-enregistré ; livré 06/11 |
| `style_drift_z` (G-2) | 2,5 (z borné à ±3) | `audit/style.py`, `Settings` | **pré-enregistré le 06/11/2026** ; un outlier unique n'atteint 2,5 qu'à partir de 8 arcs mesurés (z = √(n-1)) |
| `style_drift_min_arcs` (G-2) | 3 | `Settings` | pré-enregistré 06/11 (garde de dispersion) |
| `style_audit_max_pairs` / `_segments` / `_min_chars` (G-2) | 8 / 3 / 200 | `Settings` | pré-enregistré 06/11 (borne de coût, extraits non bruités) |
| `judge_passes` / `judge_passes_reinforced` / max | 3 / 10 / 10 | `Settings` | — |
| Désaccord inter-passes (re-juge B-6) | 1/3 de dissidence sur une clé `major+` | `Settings.judge_disagreement_rejudge` | **fixé avant mesure le 29/10/2026** (J2) — avec 3 passes, toute clé `major+` non unanime l'atteint |
| `variant_cap` | reliquat = 0 | sonde | pré-enregistré |
| `hard_window_rate` | ≤ 0,5 | sonde | pré-enregistré |
| `hard_window_share` (F-9) | 0,2 (≥ 0,5 : deux crans d'escalade) | `context/assembler.py` | **pré-enregistré le 06/11/2026** |
| `ratio_calibration` | FP ≤ 5 % **par paire mesurée** | sonde | un `ok` zh→en n'établit rien sur zh→fr ; **mesuré 02/12** : zh->fr 0/990 et 1/143 (0,7 %), en->fr 0/20, fr->en 0/20, `ok` |
| `tu_vous` (banc construit) | précision = rappel = 100 % | test | cas à verdict connu |
| `gender_agreement` (banc contrastif V-15, livré 05/11) | précision = rappel = 100 % sur l'enveloppe | test | cas construits (pronoms de sujet nuls, participes) ; demi-erreur « il est venue » = FN documenté |
| Calibration juge | ECE ≤ 0,10 ; kappa ≥ seuil `calibration.py` | `calibration.py` | — |
| `judge-length-bias` | `p > 0,05` | sonde | **mesure 02/12 (n = 60 paires)** : sonde p = 0,0048 (`alert`, p anti-conservateur en apparie), test apparie signe p = 0,132 (t exact p = 0,052, permutation p = 0,052) -> biais non confirme ; juge substitue `deepseek/deepseek-v4.1-flash-1017` (`thinking:off`), 1 passe (production : 3), echantillon 39/21 au lieu de 30/30, caveat H8 |
| `llm_data_collection` / `llm_zdr` | `deny` / `true` (defauts ; `allow`, `null` et `false` possibles) | `Settings` / `llm/config_store.py` | decision operateur du 02/12/2026 ; envoyes en `provider.data_collection` et `provider.zdr: true` uniquement pour l'hote exact `openrouter.ai` ou `*.openrouter.ai` ; `null` + `false` n'envoient aucun bloc `provider` |
| Paratexte répété (E-5b) | ≥ 80 % des chapitres | `Settings` | fixé par V-14 |

---

## 7. Protocole d'évaluation

- **Jeu annoté** par paire (J1) : ≥ 60 segments (30 dev + 30 test), objectif 200 ; stratifié
  dialogue/action/poésie/lore dense ; relecture **en aveugle**, grille MQM **identique** pour humain et
  machine ; accord inter-annotateurs mesuré quand deux annotateurs existent.
- **Piège de contamination** : au moins une œuvre **peu diffusée** comme témoin ; les œuvres
  célèbres mesurent de la mémorisation. Notoriété consignée par œuvre (`is_witness`).
- **Corpus futur (candidat, point ouvert)** : si un corpus devient necessaire, XLSum
  (https://huggingface.co/datasets/csebuetnlp/xlsum) est un point de depart possible, pas une
  reference de traduction validee ni un jeu d'or parallele (parallel gold set). C'est un corpus
  multilingue de **resume** (summarization), connu des LLM : risque de contamination/memorisation,
  donc toute affirmation de qualite exige le protocole aveugle pre-enregistre et l'arbitrage
  humain ci-dessus. Ce n'est **pas** un jeu d'or de traduction ja->fr / zh->fr : les resumes ne
  sont pas des references de traduction, et il ne permet pas de revendiquer une calibration
  juge/QA sans verifier que la tache et les etiquettes correspondent. Avant tout usage :
  verifier licence/conditions et couverture des langues, ne pas committer le texte brut, le
  garder hors git, en local et en lecture seule, et ne jamais l'envoyer a un tiers sans point
  d'arret operateur. Statut : **candidat a evaluer**, ni adopte ni mesure ; ne ferme ni
  n'invalide J9, R1 ou tout autre point.

  **Second candidat (meme statut)** : `laion/Project-Gutenberg`
  (https://huggingface.co/datasets/laion/Project-Gutenberg), romans multilingues / livres du
  domaine public (long-form), est lui aussi un point de depart possible pour de futurs besoins
  de corpus (texte source, profils de langues, segmentation, style, fenetres longues), pas une
  reference de traduction validee ni un jeu d'or parallele. Ce n'est **pas** un jeu d'or de
  traduction en parallele ja->fr / zh->fr : ne pas s'en servir pour revendiquer une calibration
  juge/QA/ratio sans verifier que la tache et les etiquettes correspondent. Connu des LLM :
  risque de contamination/memorisation, donc toute affirmation de qualite exige le protocole
  aveugle pre-enregistre et l'arbitrage humain ci-dessus. Avant tout usage : verifier
  licence/conditions et juridiction du domaine public, ne pas committer le texte brut, le garder
  hors git, en local et en lecture seule, et ne jamais l'envoyer a un tiers sans point d'arret
  operateur. Statut : **candidat a evaluer (point ouvert)**, ni adopte ni mesure ; ne ferme ni
  n'invalide J9, R1 ou un autre point.
- **Plan d'ablation apparié** : mêmes segments entre états ; comparaisons par test de signe ou
  bootstrap apparié ; **effet minimal détectable annoncé avant la campagne** (avec 30 à 60 segments,
  seuls de gros effets sont détectables — sinon verdict « non concluant », jamais « pas d'effet »).
  Proxys automatiques (comptes de contrôles déterministes, taux de `flagged`, QE si J9) pour trier
  entre deux campagnes humaines.
- **Etats compares** : la campagne compare des etats de code adresses par SHA (aucun tag nouveau
  n'est cree). Chaque SHA ci-dessous est un commit present dans le depot et ancetre du HEAD
  documente ; la colonne "preuve" donne le message ou le tag qui l'identifie. Un etat non liste
  ci-dessous n'est pas un etat de campagne.

  | Etat | SHA | Date | Preuve | Reproductible depuis le depot seul |
  |---|---|---|---|---|
  | (0) Baseline pre-qualite | `bc03800727d1c38afd45b95da97aaa8e83ce996f` | 2026-10-26 | tag annote `baseline-0-pre-qualite` -> commit `bc03800` ; sujet "bug fixes : 15 anomalies corrigees du pipeline (BF-01 a BF-15)" | Code: oui (aucune mesure) |
  | (1) Pilote / J2 (lot B clos) | `5e47c5c1d3b1c03dfcd99e160f47037b3ab5c2c1` | 2026-10-30 | commit "J2 B-8 ... J2 cloture" ; depart documente du pilote = tag `baseline-ab-v8a` -> `aeed2ca7ffb3e2fcad1b883db1889bc9d1e5af9c` (2026-10-27, A + B-1..B-5 + V-8a) | Code: oui ; mesures: non (`example/` et `archive/pilot-j1-20261029.db`, 29/10/2026) |
  | (2) HEAD apres J8 | `a8c887506b66f133dd2a702e617d7c2f2299324a` | 2026-12-02 | HEAD de `litellm` avant ce document ; merge docs-only ("Merge branch 'docs/post-provider-fixes' into litellm") ; dernier commit changeant du code = `08e8beafd4b809e6c1bad9f1b534c2be15652ff3` (2026-12-02) ; arbre de code identique (`git diff` vide hors `docs/` et `.kilo/`) | Code: oui (identique a `08e8bea`) |
  | J3 | `691e6f77a9861dfc290a787af488c6a9c3b9ddbe` | 2026-11-04 | commit "E-5 + F-7 ... (J3)" ; `512c29cdb30646863909fda48e36f8af4381323f` (E-5b + V-14, J3) en est l'ancetre | Code: oui ; mesures: non (`example/` et `archive/pilot-j3-20261104.db`, 04/11/2026) |
  | J4 | `e874792267ba6768d2ddcdab4e2724942b1bac70` | 2026-11-04 | commit "J4 (Lot E) : profils typographiques et linguistiques, titres traduits, export hierarchique, indicateur de prompt" ; corrections post-J4 `72cad65c6cc75cda9b1ef491c562c22fdee9d33e` non incluses | Code: oui ; mesures: non (donnees hors depot) |
  | J5 | `e296ef60cdded6e7f647245e6c958f8b105a84a4` | 2026-11-05 | commit "J5 - Pre-passe v2 ..." ; corrections post-J5 `d32125a12fb8e3a71fc743922ea021ac35a362eb` non incluses | Code: oui ; mesures: non (donnees hors depot) |
  | J6 | `9460705af3c8456a935b3d58071ca256751a54bc` | 2026-11-05 | commit "J6 - Assemblage du contexte et rendu (campagne 1) ..." ; D-9 (`54a56a6`, `0ebf601`) posterieur non inclus | Code: oui ; mesures: non (donnees hors depot) |
  | J7 | `ff0318973d4685ca6479581fd4967a9ae71b7d71` | 2026-11-06 | commit "F-10 ... (J7)", dernier commit J7 avant J8 ; sous-etapes : F-2 `8ee3ac1`, F-4 `6f1e2c6`, F-5 `e7e5cd1`, F-6 `1f5405f`, F-8 `89c43b1`, F-9 `b1a9e82` a `61e2585`, F-10 `ff03189` | Code: oui ; mesures: non (donnees hors depot) |
  | J8 | `7378347397763a6758963fa91e600b241652b4c0` | 2026-11-06 | commit "G-4 ... (J8)", dernier commit J8 avant les durcissements post-J8 ; sous-etapes : G-1 `089eb60`, G-2 `2dd85a8`, G-3 `e55ab1b`, G-4 `7378347` | Code: oui ; mesures: non (donnees hors depot) |

  Notes : les SHAs se verifient par `git cat-file -t <sha>` -> `commit`. J1 (jeu annote, 29-30/10)
  se cloture a `6365b16` ; J2 (B-8, calibration, "J2 cloture") est l'etat (1) retenu. Les fichiers
  `archive/*.db` et `example/` sont hors git (`archive/` et `example/` ignores) : la reproductibilite
  "depot seul" vaut pour le code, pas pour les mesures deja publiees. Aucun etat J2-J8 n'est
  "non identifiable par SHA" ; le repli documente, si un etat manquait, serait la base archivee
  datee (`archive/pilot-j1-20261029.db`, `archive/pilot-j3-20261104.db`).
- **Metriques** : score MQM humain, kappa juge/humain, FP/FN par controle, taux de `flagged`, cout
  et latence, **cout du juge separement**.
- **Nommage** : jeu annote de noms propres par paire **livre le 02/12** pour zh->fr
  (`tests/fixtures/naming/zh-fr.jsonl`, 108 candidats : wpilot 80 plafonnes aux entites les plus
  frequentes, wwitness 28 ; generateur `scripts/build_naming_set.py`) ; extraction deterministe
  (alias/Aho-Corasick), un seul annotateur proxy `anthropic/claude-sonnet-5.5` (D-P2) :
  **etiquettes machine**, donc accord inter-modeles et non verite humaine ; schema verifie par
  `tests/unit/test_naming_fixture.py` (JSON canonique ASCII/LF, unicite, enums). Notation MQM
  terminologie.

  **Ablations mesurees le 02/12/2026** (`scripts/eval_naming_ablations.py`, artefact
  `artifacts/naming-ablation/results.json`) :

  | Config | Realisation | Decides | Exactitude (104) | Repli identite non trace | Appels | Cout USD |
  |---|---|---|---|---|---|---|
  | (a) repli identite | forme source, sans regle ni LLM | 0 tracee (108 identites) | 15.4 % (16/104) | 108 -> ECHEC | 0 | 0 |
  | (b) mecanique seule | `nomenclature.decide`, sans LLM | 108/108 | 17.3 % (18/104) | 0 | 0 | 0 |
  | (b') = (c) litteral | mecanique persistee, perimetre namer vide pour zh-s | 108/108 | 17.3 % (18/104) | 0 | 0 | 0 |
  | (c) mecanique + namer | decision mecanique non persistee (D-N2 : forme indicative), namer sur les 108 | 108/108 | 97.1 % (101/104) | 0 | 5 | 0.0222 |
  | (d) + conseil | `review_decisions` de production (reviewer -> conseil par risque) sur (c), 13 corrections | 108/108 | 97.1 % (101/104) | 0 | 8 | 0.0190 |

  Exactitude = traitement predit (`translate` / `keep`) identique au verdict ; pour `correct`,
  le traitement de reference est celui de la forme publiee acceptee, pas une egalite de chaine.
  Les 4 `ambiguous` sont une non-decision explicite, exclue du denominateur et rapportee a part.
  **Separation des modeles** : les etiquettes d'or viennent du proxy `sonnet-5.5` ; les formes
  (c)/(d) viennent de `deepseek` / `glm` / `mimo`, sans recouvrement avec l'annotateur. Matrice
  de confusion (c)/(d) sur 104 noms : 88 `translate -> translate`, 0 `translate -> keep`,
  13 `keep -> keep`, 3 `keep -> translate` (les 3 desaccords sont les lignes detaillees plus bas).
  (a) est un **contrefactuel de mesure** : la production ne persiste jamais ce repli (D-N1), ce
  n'est pas un mode atteignable. Le critere d'acceptation porte sur le repli non trace et la
  couverture, pas sur l'exactitude. Critere d'acceptation : (a) **ECHOUE** (108 replis identite
  non traces) ; (b), (c), (d) **PASSENT** (0 repli non trace, 100 % des noms traites). Le gain
  d'exactitude vient du namer (b -> c) ; le conseil corrige 13 formes sans changer le taux de
  traitement (c = d). Trois desaccords residuels en (c)/(d) sont des divergences editoriales sur
  des noms propres que l'annotateur veut conserver (`Fei Long`, `Ju Lingshen`) ou en `should_keep`
  (lac Yangcheng) que le namer traduit (`Gros Dragon`, `le Colosse divin`, `le lac Yangcheng`).
  Cout total 0.04123 USD (namer 5 appels / 0.022195 ; reviewer 5 / 0.008649 ; council 3 /
  0.010385). Modeles de mesure : namer `deepseek/deepseek-v4.1-flash-1017`, reviewer
  `z-ai/glm-5.3-flash`, council `xiaomi/mimo-v2.6-pro` ; `qwen/qwen3.8-flash` (namer configure)
  a echoue en rate limit apres 14 retries, substitution de mesure uniquement, configuration de
  production inchangee. Limites : 108 noms, un seul annotateur machine, classifieur de
  traitement grossier. **Caveat ferme le 05/12/2026 (D-N11)** : la production n'est plus la
  configuration litterale (b') ; la pre-passe normale ne persiste plus aucune decision
  mecanique et donne au namer **tout le perimetre** (toutes les entites non decidees), avec les
  candidats bornes et la politique de noms contraignante. (c) et (d) decrivent donc desormais
  le comportement de production, pas seulement un contrefactuel de mesure ; (c) litteral reste
  l'etat historique mesure (0 appel). Les mesures et leurs caveats historiques (etiquettes
  machine, annotateur proxy unique, exactitude de traitement et non qualite de forme) sont
  inchanges. Le harnais refuse la base `pilot.db` du depot, n'ecrit
  que sous `artifacts/` et rejoue les appels par cle d'idempotence (ordre du jeu fixe).
- **Collisions d'alias residuelles (02/12/2026)** : mesure deterministe Aho-Corasick
  (`scripts/measure_alias_collisions.py`, artefact
  `artifacts/prepass/2026-12-02-alias-collisions.md`) sur la table d'alias courante
  (derniere version par `(entity_id, alias_form)`) et le corpus des deux oeuvres :
  **0 collision de table et 0 collision d'etendue** -- wpilot 339 entites / 372 alias
  courants / 990 segments, wwitness 28 / 29 / 143. Definition figee avant comptage : une
  meme forme courante portee par >= 2 IDs d'entite, et une meme etendue `[start, end)`
  revendiquee par >= 2 IDs. La revendication CHECKLIST "collisions residuelles = 0" tient
  pour les alias source ; les collisions de **forme cible** (A-8, 3-5 au gel) sont une
  metrique distincte, deja close par N3. **PostgreSQL (02/12/2026)** : les memes lignes
  pilote chargees dans un PostgreSQL 16.16 jetable donnent les memes compteurs (wpilot
  0/0/0, wwitness 0/0/0) ; la mesure lit la base dans une transaction `READ ONLY`
  (`--db postgresql+psycopg://... --load-from pilot.db`), artefact
  `artifacts/prepass/2026-12-02-alias-collisions-pg.md`. Le trou de couverture
  "PostgreSQL non exerce" est donc ferme.
- **Ablation deterministe non-juge mesuree le 02/12/2026** (`scripts/eval_ablation_campaign.py`,
  module `factory/evaluation/ablation.py`, artefact
  `artifacts/ablations/2026-12-02-deterministic-ablation.md` + `.json`) : lecture seule des
  bases archivees, aucun appel LLM, aucun juge, aucune re-traduction. Aucun manifeste de run
  ne porte les SHAs documentes : les trois etats mesurables sont donc `PARTIAL` (mesures
  reelles, attribution au SHA non prouvee). `baseline-0` `bc03800` et J4-J8 restent
  `NOT AVAILABLE` (aucune base ni artefact dans `archive/`, a la racine ou dans les workspaces
  distants inspectes ; plan section 7 documente "mesures: non").

  | Etat | Base | Traductions (segments finaux) | Statuts accepte/flag/superseded | Ratio median zh->fr | QA det. (reparation/flag) | Appels hors juge / juge | Cout hors juge / juge USD |
  |---|---|---:|---|---:|---|---:|---:|
  | (1) pilote/J2 | `pilot-j1-20261029.db` | 1735 (1735) | 1612/123/0 | 4.1534 (n=934) | 28 (0/28) | 975 / 1955 | 0 / 0 |
  | J3 | `pilot-j3-20261104.db` | 3183 (1878) | 1194/684/1305 | 4.0888 (n=1076) | 56 (42/14) | 2787 / 8614 | 0 / 31.130110 |
  | HEAD | `pilot.db` | 2438 (1133) | 510/623/1305 | 4.0888 (n=1076) | 48 (42/6) | 2787 / 8614 | 0 / 31.130110 |

  Comparaisons appariees sur les segments communs : pilote->J3 (1735 communs, 0 segment
  seulement dans le pilote, 143 seulement dans J3 ; ratio median 3.6444 -> 3.5806 sur 1515
  mesures) ; J3->HEAD (1133 communs, 745 seulement dans J3, 0 seulement dans HEAD ; ratio
  median 4.0888 -> 4.0888, aucune transition de statut sur les 1133 segments). Les statuts
  refletent l'historique des runs persistes, pas une qualite de traduction ; le cout et la
  latence sont cumules dans `llm_calls` et non attribuables a un SHA sans manifeste de run.
  La selection par segment est la derniere ligne ecrite (attempt max, puis id max), pas le
  `published_row_id` epingle : les statuts `superseded` restent visibles. Les modeles non
  tarifes par la carte du SDK restent a 0 $ (assume). **Reste bloque par le
  juge et la depense** : score MQM humain, kappa humain/juge, FP/FN par controle, QE
  neuronale, verdict de qualite, et cout d'un etat non archive (nouveaux appels LLM requis).
- **Critère d'acceptation global** : kappa juge/humain ≥ seuil sur chaque paire testée ; 0 segment
  « copie de source » non détecté sur le jeu adverse ; 0 écart de genre non signalé sur les
  personnages à genre connu ; rerun sur même œuvre = mêmes clés ; aucune traduction publiée ne
  devient périmée sans `context_hash` correspondant ; aucun contournement d'invariant.
- **Limites assumées** : aucune sonde ne mesure la qualité de traduction ; un test de propriété qui
  passe ne prouve pas l'absence de défaut hors de son générateur ; les sondes synthétiques prouvent
  que l'**outil** est juste, pas que les données réelles se comportent pareil.

---

## 8. Migrations et compatibilité

Derniere migration fusionnee : **`0035`** (confirmation de la politique de traduction
des noms par oeuvre). La chaine **`0023`-`0035`** est fusionnee : `0023` notes d'auteur, `0024` metadonnees d'oeuvre +
`prompt_fingerprint`, `0025` pre-passe v2, `0026` `address_matrix.niveau`/`entities.role`, `0027`
`llm_roles.temperature`, `0028` `audit_findings`, `0029` index d'audit, `0030` reglages de
raisonnement par role, `0031` payloads de debug `llm_calls`, `0032`
`works.translation_policy`/`translation_policy_origin`, `0033` provenance des appels juge
(`job_id`, `chapter_id`, `window_id`, `pass_index`, `judge_passes`, `batch_index`,
`hard_window_reason`), `0034` `llm_backends.rate_limit_per_second`, `0035`
`works.translation_policy_confirmed_at`. Les migrations `0033`, `0034` et `0035` sont
additives, nullables, sans backfill, patches SQLite idempotents. `0033` rend la latence et
la qualite attribuables par passe et par unite de travail ; **la mesure du taux de
reussite par passe reste ouverte**.
L'hygiene de rejeu SQLite
est livree : `llm_roles.temperature` (0027) et l'index composite (0029) rejoues par
`SQLITE_COLUMN_PATCHES`/`SQLITE_INDEX_PATCHES` (01/12), puis les colonnes `llm_calls` de
0031 et les colonnes de politique de 0032 rejouees de facon idempotente (03/12, memes
types/nullabilite qu'une base migree, aucun backfill). Chaque migration est
**nullable, sans backfill**, `down_revision` =
dernière réellement fusionnée, toute colonne ajoutée dans `SQLITE_COLUMN_PATCHES` ; les numéros
sont attribués à la fusion (jamais réservés d'avance). Prévues, par jalon :

| Jalon | Contenu |
|---|---|
| J2 | `qa_results.threshold_set` (estampille du `ThresholdSet`, §2.1) |
| J3 | `chapter_author_notes` (E-5/E-5b, cause) : `0023` *(livré)* ; drapeau/segment `title` si E-4 y est avancé |
| J4 | `work_metadata` (E-4, étape « métadonnées ») + `translations.prompt_fingerprint` (§2.3) — `0024` |
| J5 | `entities.gender` + `gender_from_chapter`, marqueurs de personne, `disambiguator`, `alias_of` daté, `supersedes`/`statut`/`camp` des faits (D-5) — `0025` *(livré 04/11)* |
| J6 | `address_matrix.niveau` (P9), `entities.role` (D-8) — `0026` *(livré 05/11)* ; l'état de fin d'arc structuré (D-7) est **dérivé** de la bible à sa date (source unique, invariant 3) — pas de colonne, sa ref `arc_state` digère le texte rendu |
| LLM | `llm_roles.temperature` : `0027` *(livré)* |
| J8 | `audit_findings` (G-1) : `0028` *(livré 06/11, rondes et statuts persistés)* ; index composite : `0029` *(livré, hygiène SQLite 01/12)* |
| LLM | reglages de raisonnement par role : `0030` *(livre)* ; payloads de debug opt-in `llm_calls` : `0031` *(livre 02/12, defaut desactive, hygiene SQLite 03/12)* |
| Nommage | politique de traduction des noms par oeuvre (D-N10) : `0032` *(livre 03/12, hygiene SQLite 03/12)* |
| Provenance | provenance des appels juge : `0033` *(livre, additive nullable, hygiene SQLite ; mesure du taux de reussite par passe encore ouverte)* |
| Debit LLM | limite de debit par backend : `0034` *(livre, colonne nullable `llm_backends.rate_limit_per_second`)* |
| Nommage (confirmation) | confirmation de la politique de traduction des noms : `0035` *(livre, colonne nullable `works.translation_policy_confirmed_at`)* |

V-8a n'a pas de migration (champ JSON optionnel dans la provenance du juge).

- **Invalidation volontaire** : voir §2.3 ; `impact_preview` exact avant toute écriture ; les œuvres
  terminées gardent leurs textes publiés.
- **Titres** : segments `title` ajoutés sans renuméroter les segments existants (invariant 1).
- **Scores** : jamais de comparaison entre deux `score_version` ni deux `ThresholdSet`.
- **Rôles** : aucun rôle nouveau ; `G-2` utilise `analyst` ; la confirmation (`B-4`) utilise `judge`
  (cartes-guides à documenter).
- **Dépendances** : `rapidfuzz` épinglée, `lingua` optionnelle épinglée ; dégradation sûre si absentes
  (contrôle désactivé et signalé).
- **Prompts** : `prompts_version = "v5"`, `v3`/`v4` figés ; `v5/` s'édite en place sous la garde de
  l'empreinte de contenu.

---

## 9. Tests (priorités d'`AGENTS.md`)

**Unit (sans LLM)** — contexte (hash alias/noyau/texte de résumé, déterminisme, anti-spoiler
chapitre 1 vs 300, parité traduction/invalidation) ; alias (frontières par profil source,
`_compact`) ; alignement (doublons, superflus, manquants, rappel limité) ; juge (clé sans sévérité,
plancher, repli, confirmation, amorces, score invariant à la taille de fenêtre, verdict par segment) ;
contrôles (génériques, exhaustivité, gradation, nombres à frontières, tu/vous par segment et à date) ;
typographie (golden par profil, propriétés, indépendance vis-à-vis du modèle, non-régression de
`1,234` et de la casse des titres, `fr-CA`/`fr_FR`) ; genre (extraction → réduction → rendu → hash,
`unknown` jamais inventé) ; orchestration (couture du dernier lot, point fixe, budget agrégé,
`BudgetExceeded` non retryable) ; seconde chance ; paratexte (extraits minimaux versionnés, **jamais**
les chapitres de `example/`).

**Intégration (LLM simulé)** — pipeline zh→fr, en→fr, ja→fr, ru→fr (profil de repli signalé, copie
de source détectée en en→fr) ; boucle d'audit (écart injecté → re-traduction ciblée → ré-audit →
arrêt sans ping-pong) ; reprise après crash sous Temporal avec le nouveau hash.

**Évaluation** : §7.

---

## 10. Risques et garde-fous

- **Coût** : juge (10 passes, confirmation, re-juge, contexte étendu, rondes de réparation), delta,
  audit de dérive, fenêtrage adaptatif. Mitigations : confirmation limitée aux `critical`/`major`
  minoritaires, audit de dérive échantillonné, pilote de 20 chapitres **avant** l'échelle (J1),
  modèle de coût recalculé.
- **Invalidation massive** : `impact_preview`, jamais de re-traduction automatique.
- **Régression zh→fr** : chaque lot a un test de non-régression dédié ; les contrôles non calibrés
  démarrent `warning` (§2.2).
- **Faux positifs des contrôles génériques** : exclusions (`keep`, `author_note`), sondes V-13,
  gradation prudente.
- **Biais de l'auto-préférence, du juge, de la confirmation** : famille différente (admin),
  calibration sur jeu annoté, précision de confirmation mesurée (H15), **garde de capacité du juge**.
- **Contamination** : œuvre peu diffusée dans le jeu annoté.
- **Dérive des seuils** : `ThresholdSet` versionné, estampillé (§2.1).
- **Genre mal extrait** : `unknown` plutôt qu'invention, vote pondéré, édition humaine prioritaire,
  invalidation ciblée par entité.
- **Biais de langue** : aucune règle par paire dans le code ; `languages.py` seule source de règles
  linguistiques par profil ; revue de code dédiée à chaque lot.
- **Qualité de la pré-passe** : une mauvaise décision se propage partout ; la pré-passe mérite le
  plus gros investissement de QA (revue complète, routage par risque, D-4).
- **Couche LLM** : points valides sur un fournisseur reel (02/12/2026, CHECKLIST section 16) -- la surface
  `/responses` est utilisable avec `mcp==2.2.0` epingle (litellm 1.106.3 importe
  `litellm.responses.mcp.*` sans condition sur ce chemin) ; le cout suit le fournisseur
  (`usage.cost` -> `usage.cost_details` -> parametres caches du SDK -> `completion_cost` avec l'id
  d'origine -> `None`, avertissement unique par run/modele) ; la politique OpenRouter est imposee
  par requete via `llm_data_collection` (`deny` par defaut) et `llm_zdr` (`true` par defaut),
  limitee a l'hote exact OpenRouter (decision operateur du 02/12/2026). Restent : options de
  thinking publiees
  (`supported_parameters`), TTL du cache de catalogue (rafraichissement manuel).

---

## 11. Documents de référence (clos, non fusionnés)

Ces documents décrivent des chantiers **terminés** ; ils restent la référence de leur périmètre et
ne portent plus de travail ouvert (les restes figurent ici et dans la CHECKLIST).

| Document | Périmètre |
|---|---|
| `docs/architecture.md` | architecture et décisions D1–D14 (§8.2/8.3 actualisés le 27/10 : score MQM, verdict par segment, confirmation, génériques) |
| `docs/implementation-plan.md` | structure du dépôt (partiellement périmé : `models.yaml`, passerelle `httpx`) |
| `docs/plan-migration-litellm.md` | couche LLM : décisions D-M1…D-M30, annexe 2 (cartes-guides) — **fait foi** pour la couche LLM |
| `docs/plan-ingestion-txt.md` | ingestion TXT multilingue |
| `docs/plan-webui.md`, `docs/rapport-ui.md` | web UI de pilotage ; `rapport-ui` fait foi pour la structure des écrans |
| `docs/rapport.md` | état technique, acquis et contradictions tranchées (acquis 6 et §10 alignés sur ce plan) |
| `docs/rapport-bug-fixes.md` | journal BF-01…BF-15 |
| `docs/deployment.md` | déploiement |


---

# Annexes — spécifications et décisions de référence conservées des plans fusionnés

*Ajoutées le 27/10 après constat que la première fusion (2300 → 761 lignes) avait supprimé, outre la
prose redondante, des spécifications d'exécution, des écarts assumés et des règles de contrainte qui
sont des décisions de référence. Source : `git show HEAD~0:docs/plan-*.md` avant suppression
(historique git).*

## Annexe A — Spécifications des tests de propriété et des bancs (V-2 à V-11)

**A.1 H1 — idempotence de la typographie.** Propriété `apply_typography(apply_typography(x)) ==
apply_typography(x)` **par profil du registre** (un profil sans typographie déclarée fait échouer le
test d'inventaire). Alphabet ciblé aux interactions : espaces de toutes sortes (U+0020, NBSP, U+202F),
ponctuation haute `: ; ! ?`, guillemets de toutes conventions (`"`, `«»`, `“”`, `「」`), apostrophes,
tirets, points de suspension, balisage (`<i>`, `</i>`, `<br/>`). Profil `ci` : `max_examples=200`,
`derandomize=True`, `database=None` (un échec doit échouer à chaque exécution) ; profil `explore` :
`max_examples=5000`, hors CI ; tout contre-exemple trouvé est recopié en `@example`. Formulation
retenue : « idempotent sur 5000 entrées générées incluant tous les cas connus », **jamais** « prouvé ».
Propriétés additionnelles : (1) **préservation du balisage** — `INLINE_TAG_RE.findall` identique avant/
après ; la regex était dupliquée à trois endroits (`qa/deterministic.py`, `export/epub.py`,
`ingestion/segmenter.py`) : un test d'inventaire vérifie leur égalité ; (2) **préservation du contenu
alphabétique** (suite des caractères `isalnum()` inchangée) ; (3) **indépendance vis-à-vis du modèle** :
`""`, `" "`, NBSP, U+202F avant `? ! ; :` donnent le même résultat ; (4) **gardes** : `://`, `\d:\d`,
nombres ne reçoivent jamais d'espace insérée.

**A.2 H4 — couverture du `context_hash`.** Test d'exhaustivité par **mutation d'entrée** : assembler un
contexte de base ; pour chaque champ (alias, texte de résumé d'arc/œuvre/précédent, décision, fait, règle
d'appel, relation, risque, guide de style, `last_translated`, version de prompt, modèle) produire une
variante qui ne change que ce champ ; assertion croisée `rendu(base) != rendu(variante) ⇒ hash(base) !=
hash(variante)`. Champs énumérés **par introspection pydantic** (`model_fields` de `Bible`/`Continuity`) :
un champ ajouté sans classement « rendu / non rendu » fait échouer l'inventaire. **Contre-propriété
(sur-invalidation)** : `rendu(base) == rendu(variante) ⇒ hash égal` — mesure le coût de re-traduction
inutile. **Limite assumée** : une chaîne codée en dur dans un `_block_*` n'est couverte que par
`CONTEXT_RENDER_VERSION` (revue de code à chaque changement de `_block_*`).

**A.3 H3 — anti-spoiler.** Propriété : pour tout chapitre `c` et toute entité `e`, le **texte rendu** du
contexte ne contient aucun alias de `from_chapter > c` ni fait de `revealed_at_chapter > c` ; bible
synthétique à `from_chapter` aléatoires, assertion sur le rendu (pas sur l'objet). *Elle teste le filtre
sur la donnée `from_chapter` ; la sémantique de révélation d'identité exige D-4.*

**A.4 H2 — `variant_cap`.** `variant_candidates` est pure et déterministe, le plafond un simple
`candidates[:_MAX_VARIANT_VALIDATIONS]` : l'effet est calculable exactement sans LLM. Loi vérifiée sur
corpus synthétique à noms composés (« Zhang San » / « Zhang » / « Zhang Laoda ») : `dropped == max(0,
len(candidates) − 100)` et `dropped` est toujours le sous-ensemble de plus faible fréquence. Sur
`example/` (20 chapitres, ~45 400 caractères CJK) le plafond ne sera probablement pas atteint : `ok`
sans valeur démonstrative, la preuve reste le test synthétique. Après D-3 la sonde mesure le reliquat.

**A.5 H5 — `ratio_calibration`.** Entrée : JSONL `(source, traduction_humaine, paire)` ; sortie :
quantiles 1 %/99 % par **famille de scripts** et taux de faux positifs de `check_ratio` aux bornes
effectives (état `pair` via `RATIO_BOUNDS`, sinon `default` par famille de scripts, ou `online` au-delà
de `RATIO_ONLINE_MIN_SAMPLES` = 30 segments mesurés) et proposées — une traduction humaine n'est pas fautive
par définition, tout signalement est donc un faux positif. Verdict `alert` si FP > 5 % ; la sonde
**propose** des bornes pour `LanguageProfile`, **ne mute jamais** le code ; aucune paire n'est bloquée par
l'absence de corpus (les défauts génériques restent `warning`). Test CI : paires dont le ratio
est tiré d'une log-normale connue (graine fixe), la sonde retrouve les quantiles à la tolérance près.
**Limite d'étalon** : la traduction anglaise de `example/` est une traduction de fans (crédits
`Translator: Strivon, Ash  Editor: Geoffrey_, Lancent`) : bon pour des **longueurs**, nul pour la qualité
ou la terminologie.

**A.6 H6 — banc `tu_vous` (précision et rappel).**

| Cas | Texte | Règles | Attendu |
|---|---|---|---|
| nom commun | « Un ton froid. » | A↔B `vous` | pas de violation (`_FR_TU_RE` ne matche plus `ton`) |
| deux couples | A↔B `vous` + A↔C `tu` dans la fenêtre | — | pas de violation |
| règle future | règle `vous` à partir du ch. 50, fenêtre ch. 3 | — | pas de violation |
| vraie violation | « Tu es là, monsieur ? » | A↔B `vous` | violation sur le **bon segment** |

Le **rappel** est la garde contre la sur-correction (un contrôle muet aurait 0 faux positif et 0 rappel).
Taux réel sur œuvre : sonde `tu_vous_rate`, indice seulement (aucune vérité terrain sans humain).

**A.7 Classe J.** *H8* : perturbation « allongé sans changement de sens » (adverbe neutre, gabarit),
`P(score_allongé > original)`, binomial bilatéral, `n × 2 × passes` appels sous `Budget` ; garde CI par
transport stub **biaisé par construction** (score croissant avec la longueur) vs **neutre** — la sonde doit
détecter le premier et ne pas accuser le second. *H9* : `reliability_table` (tranches `[0,0.2)…[0.8,1]`,
part réellement `accepted` selon l'humain) et `ece` ; si ~90 % des segments tombent dans la dernière
tranche, `CONFIDENCE_THRESHOLD = 0,6` est inopérant. `JudgePass` ne persistait par passe que `confidence`
et `issue_count` : le nombre d'issues `major+` par segment et par passe est **irrécupérable** sans V-8a ;
sans lui, `judge_agreement` rend `skipped`. `example/` n'est **pas** un jeu annoté (aucune décision humaine
ni MQM) : il ne peut fournir que des segments à annoter.

**A.8 Corpus `example/` — faits mesurés et règles.** *Forty Millenniums of Cultivation* (修真四万年),
chapitres 1–20, deux EPUB : zh `OEBPS/ch001.xhtml…`, 990 `<p>` ; en `OEBPS/Text/0001_Chapter_1.xhtml…`,
1038 `<p>` (+48, +4,8 %) ; titres zh `第1章 法宝坟墓` contre `Chapter 1` seul. Après retrait des crédits
(+1 par chapitre), écart résiduel +1 à +4 par chapitre, fusions/scissions dès le ~8ᵉ paragraphe du
chapitre 7 : **tout appariement par index est faux**. Règles : (1) aucun test CI ne dépend de `example/`
(ignoré par git, `.gitignore`) — corpus synthétiques et **extraits minimaux versionnés** (quelques
paragraphes, citation courte, jamais de chapitre entier, œuvre protégée) ; (2) les sondes sur données
réelles lisent `example/` s'il existe, sinon `skipped` — jamais `ok` ; (3) le chemin du corpus est un
**paramètre** (`--corpus-dir`, défaut `example/`) ; (4) œuvre sous droit d'auteur : mesure locale, ni
versionnée, ni publiée, ni envoyée à un tiers par une sonde (les sondes M sont sans LLM ; une sonde J qui
envoie du texte à un modèle exige une décision explicite de l'opérateur).

| Hypothèse | Usage de `example/` | Valeur |
|---|---|---|
| H5 `ratio` | quantiles zh→en au niveau **chapitre** (puis paragraphe via aligneur) | forte pour mesurer `_DEFAULT_RATIO` sur paire non calibrée ; ne calibre pas zh→fr |
| copie de source (H11) | segments « cible = source » fabriqués + vraies traductions anglaises (négatifs) | forte en zh→en ; **ne valide pas le cas dur latin→latin** |
| cas `Lake Rusty.` | segment réel `铁锈湖。` ↔ `Lake Rusty.` (chap. 1, 1ᵉʳ paragraphe) | très forte, un seul exemple n'est pas un taux |
| H2 | candidats de fusion sur 20 chapitres | faible (probablement `ok` sans valeur) |
| H6, H7 | aucun (cible `fr` / bible pré-passée requises) | nulle |
| H1, H3, H4 | aucun | sans objet |

`V-11` (livré) : chargeur réutilisant `parse_epub`, crédits retirés par motifs configurables, appariement
par index de chapitre, JSONL `{chapter, source_chars, target_chars, …}`. `V-12` (aligneur monotone type
Gale-Church) : **tranche le 02/12**, aligneur adopte pour l'appariement par paragraphe de l'evaluation
(990/990 source et 1033/1033 cibles, 25,9 % de groupes non 1-1, ecart median de longueur 9,0 % vs 13,1 %,
cout median 9,9 ms/chapitre) ; le cablage en production reste hors perimetre. Decision et mesures dans
`docs/decisions/2026-12-02-v12-aligner-decision.md`.

- **Corpus futurs (candidats ouverts, hors `example/`)** : XLSum
  (https://huggingface.co/datasets/csebuetnlp/xlsum) et `laion/Project-Gutenberg`
  (https://huggingface.co/datasets/laion/Project-Gutenberg) sont des points de depart possibles,
  pas des references de traduction validees ni des jeux d'or paralleles ; contamination LLM
  connue, protocole aveugle pre-enregistre et arbitrage humain requis ; verifier
  licence/conditions et juridiction du domaine public, ne pas committer le texte brut, garder
  hors git, en local et en lecture seule, aucun envoi a un tiers sans point d'arret operateur.
  Statut : candidat a evaluer, J9/R1 intacts (voir section 7).

## Annexe B — Nommage : causes racines et écarts assumés (livré)

**Causes racines d'origine** : (1) une non-décision persistée comme décision (`target_form` non nul) ;
(2) mécanique (« quelle romanisation ? ») et éditorial (« faut-il traduire ? ») confondus ; (3) revue
limitée au top 200 ; (4) revue par vote seul, sans critères ni routage par risque ; (5) acquiescement : la
justification de repli présentée au relecteur ; (6) aucune cohérence entre entités composées.

**Constantes et clés** : lots `NAMING_CHUNK = 30`, `JUDGE_CHUNK`, `COUNCIL_CHUNK` ; `NAMING_INPUT_VERSION`,
`COMPOSITE_INPUT_VERSION` ; `review_max_decisions` (borne de coût, illimité par défaut) ;
`naming_confidence_threshold = 0,6` ; clé du namer `idempotency_key("naming", work.id, f"b{lot}.{digest_ids}",
prompt_version, model)` sur IDs, jamais du texte ; décisions d'un lot nourrissent le suivant via un
résumé borné (pas de dépendance séquentielle stricte). Un point routé au conseil sans décision de sa part
reste en l'état (jamais de forme vide).

**Écarts assumés par rapport aux spécifications** :
- **N3** : la confiance voyage comme donnée de `NomenclatureDecision` ; `mechanical_form` n'est remplie
  que pour une décision mécanique ; messages « arbitrage du conseil » ; une décision `human` n'est jamais
  relue.
- **N4** : routage de la **seule entité englobante** (la composante garde ses verdicts propres) ;
  comparaison limitée au périmètre relu (une composante `human`/`inherited` n'est pas re-tranchée) ; la
  table d'alias n'étant pas dans l'empreinte des décisions, `_composite_digest` entre dans la clé du lot
  (une œuvre pré-N4 rejoue sa relecture une fois).
- **N5** : confiance en **colonne** (`0020`) plutôt que dans la justification ; `_confidence_from_justification`
  **reste** en repli de reprise (lignes persistées entre N3 et la migration) — ne pas le supprimer ; le
  retrait du marqueur « Confiance : … » change l'empreinte `_decisions_digest` (la relecture rejoue une fois).
- **N6** : (a) la ratification porte sur **toutes** les propositions namer courantes (pas de sélection à la
  souris ; ratification unitaire par l'éditeur d'entité) ; (b) clés i18n `models.guide.<role>.*` (convention
  LiteLLM) et non `models.role.namer.*` ; (c) l'indicateur des non décidées vit sous l'en-tête de page ;
  (d) le filtre « keep » matche la stratégie courante contenant `keep` (les corrections du conseil
  déclarent désormais leur stratégie et leur confiance, alignées sur le namer) ; (e) l'aperçu `undecided` simule des décisions **placeholder** (`id="sim:…"`, jamais
  persistées) : exact sur le rendu, borne haute pour les empreintes périmées ; (f) l'aperçu de ratification
  ne pré-bumpe pas la version au-delà du max des v+1. **Durcissement post-revue** : verrou optimiste
  **ancré sur l'aperçu** (`expected_versions` renvoyées par le client ; une proposition changée depuis est
  `skipped`, une carte vide `{}` écarte tout) ; apply refusé (409) tant qu'un job écrivant des décisions
  namer est actif (pré-passe, re-nommage, pipeline) — la fenêtre de course du correcteur du conseil est fermée
  par la sérialisation des jobs, pas par un verrou de ligne.
- **N7** : (a) l'aperçu est une **borne haute** (formes cibles inconnues avant le namer ; invalidation
  réelle exacte) ; (b) `frequency` reconstruite = alias le plus fréquent (proxy, ordonne les lots seulement) ;
  (c) collisions/composées évaluées dans le périmètre relu ; (d) un crash entre namer et revue saute l'entité
  déjà re-tranchée au re-jeu ; sans `namer.md` rien n'est écrit (dégradation visible).

**Tests de référence** : `test_nomenclature`, `test_naming`, `test_review`, `test_composition`,
`test_rename`, `test_bible_families_persist`, `test_series_inheritance`, `tests/web/test_bible.py`,
`tests/integration/test_prepass_pipeline.py` (`test_prepass_never_retranches_human_or_inherited`,
`test_prepass_naming_for_identity_profiles`), `tests/orchestration/test_cli_jobs.py`.

## Annexe C — Points solides à conserver (vérifiés par l'audit)

`qa/term_check.py` (frontières de mots, flexions par profil cible, modes par type d'entité, insertions
parasites sur alias connus) · `qa/omission.py` (baseline auto-calibrée par strate, indépendante de la
paire) · clés d'idempotence du juge · fenêtrage dynamique et repli par division · `evaluation/calibration.py`
(kappa de Cohen, balayage de seuil, `MIN_ANNOTATED = 30`) · `evaluation/bench.py` (`sample_stratified`,
`segment_stratum` — seul mécanisme d'échantillonnage stratifié, à réutiliser par les sondes).

## Annexe D — Cartographie des fichiers par jalon

| Fichier | Jalons | Changement |
|---|---|---|
| `context/assembler.py` | J5, J6, J7 | genre, matrice dirigée, anti-spoiler révélé, état de fin d'arc, budget de préfixe, étiquette « source non traduite », type de segment |
| `context/alias_index.py` | J5 | frontières de mots par profil source, filtre de chapitre |
| `translation/translator.py`, `scene.py`, `repair.py` | J3, J7 | fenêtrage adaptatif (F-7), guide de style à l'analyste, réparation à contexte complet |
| `translation/pipeline.py` | J2, J7 | re-juge sur désaccord, réparation locale, `ThresholdSet` |
| `qa/routing.py`, `qa/judge.py` | J2 | seuils lus du `ThresholdSet`, re-juge, contexte étendu du juge |
| `qa/deterministic.py`, `qa/generic.py` | J2, J6 | collecte exhaustive, ratio/nombres/dialogues, contrôle d'accord, requalification de gradation |
| `models/prepass.py`, `models/qa.py` | J5 | genre, honorifique, auto-désignation, `disambiguator` |
| `prepass/{map,reduce,style_guide,summaries}.py` | J5, J6 | extraction enrichie, fusions avec contexte, `alias_of` daté, guide sur extraits, résumés par la tête |
| `export/typography.py`, `languages.py`, `export/epub.py` | J4 | profils, titres traduits, libellés, TOC hiérarchique, JSONL complet |
| `ingestion/cleaner.py`, `languages.py` (`CleanerRules`) | J3 | paratexte de traducteur (E-5b), notes d'auteur |
| `audit/{arc_audit,invalidation,closed_loop,style,findings}.py`, `temporal/{book_workflow,activities/*}.py` | J8 | boucle fermée, dérive, règles à date, budget agrégé |
| `db/orm.py`, `db/persist.py` + migrations | J2–J8 | §8 |
| `evaluation/{probes,calibration,parallel_corpus}.py`, `cli.py` (`probe`), `config.py` | J1–J3 | sondes V-8…V-15, `reliability_table`/`ece`, `ThresholdSet`, seuils |
| `web/routers/…evaluation…`, `webui/…`, `locales/parts/*.en.json` | J6, V-10 | genre éditable, onglet « Sondes », résultats d'audit |
| `prompts/v5/*` | J5, J7 | `extract.md/json`, `translate*.md`, `scene.md`, `repair.md` |
## Annexe E — Protocole du pilote J1 (prêt à exécuter)

*Rédigé le 27/10. Les mesures sont descriptives : seuls critères d'arrêt = 0 job en échec, 0
troncature non résolue, V-8a complet. Le premier passage seul fait foi pour le coût (un re-jeu
sert du cache et n'est pas refacturé).*

**E.0 Décisions prises le 27/10 (déléguées par l'opérateur)**
1. **Envoi du texte à des fournisseurs LLM : accepté** pour le pilote, via le backend du `.env`
   (OpenRouter, clé à limite dure de 50 USD, 48,41 USD restants le 27/10). Conditions : seul
   `example/` est envoyé ; mesure locale, rien de versionné ni publié ; **le réglage de
   confidentialité du compte OpenRouter** (refus de l'entraînement sur les prompts / rétention nulle)
   **reste à vérifier par l'opérateur** — non vérifiable depuis le dépôt.
2. **Œuvre : `example/` seul** (20 chapitres de la même œuvre en chinois et en anglais). Trois chaînes :
   - **A — zh→fr** : EPUB chinois, 20 chapitres, work `wpilot` — pilote technique principal (coût,
     durée, taux de flags, provenance V-8a) ;
   - **B — en→fr** : EPUB anglais (traduction de fans), work `wpilot-en` — fumée non-chinoise **et**
     démonstration live du constat V12/E-5b : les crédits `Translator: … Editor: …` doivent apparaître
     comme récit et comme entités dans la bible (défaut attendu, à observer, pas à corriger ici) ;
   - **C — fr→en** : EPUB français exporté depuis A (`export wpilot`), work `wpilot-fr`, 3 chapitres —
     fumée fr→en.
   **Aucun témoin de contamination n'est disponible** : le pilote est **technique** et ne soutient aucune
   conclusion de qualité ; les sondes de contamination tournent sans `--witness` (lues comme « œuvre
   non-témoin », l'œuvre étant très diffusée). Le témoin peu diffusé reste **ouvert** (critère de sortie
   **Note 02/12/2026** : `wwitness` est declare temoin (cree apres la coupure d'entrainement des
   modeles, declaration operateur) et a ete sonde : 5 sondes, reconstruction 0 %, chute +0,10,
   aucun avertissement ; ce resultat ne vaut que pour ces 5 sondes. Le juge configure qwen n'a
   pas pu etre utilise (>10 min/appel) ; la sonde a tourne avec deepseek et 1 passe dans la copie
   DB. Le banc n'a pas termine : la mesure vient de la fonction de production avec le meme
   echantillonnage.
3. **Modèles** (imposés par l'opérateur le 27/10 parmi le catalogue OpenRouter ; tous publient sortie
   structurée et raisonnement, contexte ≥ 1 M, de 0,14 à 0,44 USD/M en entrée) — familles distinctes là
   où le garde-fou l'exige :

   | Rôle | Modèle | Famille | Réglage (porté par la ligne du modèle) |
   |---|---|---|---|
   | `translator`, `analyst`, `council` | `xiaomi/mimo-v2.6-pro` | xiaomi | thinking activé (profil `toggle`) |
   | `extractor`, `summarizer`, `chapter_rule_generator` | `xiaomi/mimo-v2.6-flash` | xiaomi | thinking coupé |
   | `judge` | `deepseek/deepseek-v4.1-flash-1017` | deepseek | thinking coupe ; confirme le 02/12/2026 (D-J18), `max_token:32768`, `output:json_schema` |
   | `namer` | `qwen/qwen3.8-flash` | qwen | thinking activé (profil `budget_tokens`, sans budget) |
   | `reviewer`, `second_chance_translator` | `z-ai/glm-5.3-flash` | z-ai | thinking activé (effort `medium` refusé par le profil publié `low/high/max` → thinking seul) |

   Contraintes vérifiées par `scripts/pilot_setup.py` : `judge` ≠ famille de `translator` ;
   `namer` ≠ `reviewer` ≠ `council` (qwen / z-ai / xiaomi) ; `second_chance_translator` ≠ `translator`
   et ≠ `judge`. **`second_chance_translator` est un rôle requis** par `config_ready` (tous les rôles
   sauf `namer`) : il est assigné, et le **gate `second_chance_enabled` reste fermé**. `.env` contient
   `FACTORY_SECOND_CHANCE=1` : la base prime, le réglage est posé fermé. Aucun modèle n'a de profil
   d'effort exploitable pour `translator` : **pas d'escalade d'effort** sur les fenêtres difficiles
   (profil `toggle`, D-M20) — limite connue de ce pilote. **Le choix du juge est une hypothèse** (petit
   modèle bon marché) : sa capacité se mesure en B-8 (garde de capacité).

   **Etat courant au 02/12/2026** : le role `judge` est `deepseek/deepseek-v4.1-flash-1017`
   (famille deepseek), thinking coupe, `max_token:32768`, `output:json_schema` ; `qwen/qwen3.8-flash`
   est abandonne comme juge (600-850 s/appel, erreurs repetees ; D-J18). Le traducteur courant est
   `z-ai/glm-5.3-flash` (D-J12) ; les autres lignes du tableau restent l'etat du pilote du 27/10.
   La requalification avec `google/gemini-3.1-pro-preview` (D-J20) est faite :
   kappa test 0,041 (barre majeure) et 0,087 (E.6), ECE 0,847, **PAS eligible** ;
   aucun juge teste ne passe la garde, le controle humain reste obligatoire.
   La derniere famille enregistree `openai/gpt-6.1-sol` (D-J21) est mesuree :
   kappa test -0,011 (barre majeure) et 0,061 (E.6), ECE 0,693, **PAS eligible**.
   Panel clos : deepseek reste le plus proche sur la mesure decisive (0,138),
   gpt a la meilleure calibration (ECE 0,693) mais aucun juge n'approche
   0,30/0,10 ; juge configure et seuils inchanges. Le
   diagnostic juge = traducteur (D-J23, glm-5.3-flash) donne kappa test -0,059
   (barre majeure), sensibilite 0/11, acceptation 96,7 % : le kappa bas est un
   effet de classe rare et de laxisme du juge, pas un defaut de mapping ; le
   diagnostic n'est pas une configuration de production (violation volontaire
   de D-M9 dans une copie de base).
   **Mise a jour du 04/12/2026 (D-J24, amendee par D-J25)** : la reference de
   calibration/adjudication du juge est desormais `anthropic/claude-opus-5.5` ;
   le recalcul initial a 60 cas donnait juge kappa majeur 0,302, kappa test
   0,278, ECE 0,281 (bras 1/3/10 kappa 0,366/0,294/0,222, ECE
   0,251/0,229/0,244 ; Kimi kappa 0,302, ECE 0,405). L'or Opus etendu a 100 cas
   supersede ce 0,302 pour le juge et le proxy : juge kappa 0,115 (IC -0,078,
   0,424), ECE 0,319 (IC 0,228, 0,419), proxy kappa -0,080, 5 repairs Opus dont
   le juge en attrape 1 et le proxy 0 ; test seul kappa 0,168 / ECE 0,375,
   eligibles seuls N=94 kappa 0,155 / ECE 0,310. **PAS eligible aux deux titres**
   a N=100. L'alignement de prompt (D-J25, 04/12/2026) est **negatif** :
   aligned-1 kappa 0,414 contre baseline 0,474 (delta -0,060), aligned-3 -0,023
   contre 0,366 (delta -0,389), ECE 0,234/0,277 > 0,10. Le nombre de passes
   n'explique pas le kappa (coude a 3 passes mais aucune eligibilite). L'audit
   des positifs de production (D-J26, 04/12/2026) confirme le diagnostic : sur
   17 lignes QA / 16 segments flagges (7 severes : 6 major + 1 critical ; 9
   mineurs), les positifs severes sont 7/7 reels mais 4/7 seulement confirmes
   major/critical (PPV 57,1 %, Wilson 25,0-84,2 %), 3/7 degrades en mineur, 0
   fabrique ; les controles portent 1/16 faux negatif major/critical (C024) et
   6/16 mineur ou pire. Une reparation automatique sur chaque major
   sur-reparerait 3/7 severes ; une acceptation automatique manquerait 1 major +
   5 mineurs sur 16 controles. Le juge est un triage utile, pas une porte
   autonome : il reste **avis consultatif seulement**, sans changement de seuil,
   prompt, modele ni passe ; les hypotheses modele/passes/prompt/meme-modele
   sont closes negatives. Prochaines mesures : refonte de grille avec jeu
   positif enrichi, ou acceptation de l'avis consultatif. J9/R1 restent ouverts ;
   seuils inchanges.
4. **Budget** : `budget_usd` = **10** (par run, pause à 90 %). Pire cas des trois chaînes : 30 USD,
   inférieur au crédit restant de la clé. Estimation attendue de quelques dollars (de l'ordre de 0,4 à
   1 M de jetons selon le modèle d'`architecture.md` §13) — **à remplacer par le coût mesuré**.
   `llm_max_concurrency` et `llm_phase_concurrency` laissés à 8 (valeurs du `.env`).

**E.1 Environnement** (ne pas réutiliser `factory.db` : schéma antérieur à LiteLLM, sans tables `llm_*` ;
l'ancienne configuration locale `models.yaml.local` n'est plus lue par rien). **Fait le 27/10** :
```
$env:FACTORY_DB_URL = "sqlite+aiosqlite:///./pilot.db"     # base de pilote (ignorée par git)
uv run python scripts/pilot_setup.py       # backend OpenRouter (clé du .env chiffrée), modèles, rôles, réglages
```
`pilot_setup.py` (idempotent, sans appel de génération) refuse toute base dont l'URL ne contient pas
`pilot`, enregistre les modèles avec leurs métadonnées publiées, assigne les 10 rôles, pose les réglages
(`budget_usd` = 10, `second_chance_enabled` = faux, lingua faux, `llm_timeout_s` = 1800, concurrences 8) et
vérifie `config_ready`. La webui (`web-user`, `npm run build`, `translate-factory web`) n'est nécessaire que
pour suivre et piloter les jobs. Etat courant du juge : aucun juge teste n'est eligible (D-J19 a D-J29) ;
depuis D-J24 (04/12/2026), `anthropic/claude-opus-5.5` est la reference designee pour la
calibration/adjudication du juge, le proxy sonnet-5.5 restant un outlier (kappa -0,080 sur l'or Opus
etendu). L'extension a 100 cas supersede le kappa 0,302 des 60 cas : juge kappa 0,115, ECE 0,319,
5 repairs Opus dont le juge en attrape 1 ; la garde de capacite echoue aux deux titres (kappa et ECE),
le nombre de passes n'explique pas le kappa (coude a 3 passes, aucune eligibilite), et l'alignement de
prompt (D-J25) est negatif. L'audit des positifs de production (D-J26, 04/12/2026) confirme le
diagnostic : 7 positifs severes (6 major + 1 critical) et 9 mineurs, 4/7 severes confirmes
major/critical (PPV 57,1 %, Wilson 25,0-84,2 %), 3/7 degrades en mineur, 0 fabrique, et 1/16 faux
negatif major/critical dans les controles (C024) : le juge est un triage utile, pas une porte
autonome. Restent requis : adjudication humaine/Opus et refonte de grille avec jeu positif enrichi (ou
acceptation de l'avis consultatif), sinon juge consultatif seulement ; J9/R1 restent ouverts, seuils
inchanges. D-J27 (04/12/2026) fixe le juge en **avis consultatif comme etat de production cible** :
aucune porte autonome, seuils (`kappa >= 0,30`, `ECE <= 0,10`), modele (`deepseek`), prompt et passes
(defaut 3 / renforce 10) inchanges jusqu'a un remplacement mesure approuve ; toute evolution doit etre
une rubrique experimentale pre-enregistree (jeu enrichi, split test/challenge, garde de capacite,
approbation explicite de l'operateur) et l'experience v7 reste ouverte, hors decision de production.
**Mise a jour du 04/12/2026 (D-J28)** : l'experience v7 est desormais **close** ; elle est
**negative pour l'eligibilite** (ECE acceptance 0,26-0,36 sur chaque jeu, garde de capacite en
echec partout ; 3 passes ne corrigent pas l'ECE et degradent le kappa challenge, 0,452 contre
0,619) mais **positive pour le design de severite** (kappa panel 0,115 -> 0,469, test 0,168 ->
0,570, challenge 0,518 -> 0,619 ; precision majeure challenge 0,571 -> 1,000 ; C008/C011/C029
degrades en mineur ; 3/6 repairs Opus manques). Aucune promotion en production : le juge reste
`deepseek`, avis consultatif seulement, seuils et passes inchanges. Prochaines options :
correction de la calibration de confiance (ECE) ou acceptation definitive de l'avis consultatif,
sans changement de production hors calibration pre-enregistree passant les deux jambes et
approbation explicite de l'operateur.
**Mise a jour du 04/12/2026 (D-J29)** : la calibration de confiance post-hoc est
**close negative**. Sur 626 cas d'ajustement (39 dev + 587 labels Opus, 20 positifs
dont 18 enrichis), le test (61) et le challenge (32) inchanges et disjoints, le
verdict combine est **FAIL** : ECE test/challenge **0,2565 / 0,2546** (v7-1) et
**0,2331 / 0,2605** (v7-3), kappa inchange et bon (0,570 / 0,619 pour v7-1),
AUC brute **0,604 / 0,619**, tous les bins peuples surestimes. Le seul map qui
passe numeriquement est une constante sans competence au taux de base (0,0798 /
0,0998), explicitement non eligible, rapportee seulement comme plancher de
prevalence ; aucun artefact de production n'est eligible. Le juge reste
**avis consultatif seulement** : aucun prompt v7, aucun map, aucun seuil ni passe
change, aucune integration. Tout travail futur doit refondre la sortie de
confiance ou accepter l'avis consultatif, avec calibration pre-enregistree et
approbation explicite de l'operateur ; J9/R1 restent ouverts.
**Mise a jour du 04/12/2026 (D-J30)** : le routage applique l'avis consultatif :
le juge ne produit plus `repair`, seulement `flagged` ; seuls les controles
deterministes bloquants reparent, et `repair_targets` ignore les issues du
juge. Seuils, score, prompts, modele, passes et seconde chance inchanges ;
D-J27 reste en vigueur, J9/R1 restent ouverts.
Le suivi est porte par le backlog juge de `docs/CHECKLIST.md` section 10, OPEN et bloque par
conception jusqu'a la fin des unites independantes du juge.

**E.2 Ingestion et contrôle**
```
uv run translate-factory ingest "example/修真四万年_第1-20章.epub" --work-id wpilot --target-lang fr
uv run translate-factory ingest "example/Forty Millenniums of Cultivation CH 1-20.epub" --work-id wpilot-en --target-lang fr
uv run translate-factory status
```
Relever pour chaque œuvre le rapport d'anomalies (chapitres, trous, replis) et la langue source
détectée (`zh-s`, `en`). Sur `wpilot-en`, constater les crédits ingérés comme récit (E-5b).

**E.3 Pré-passe (œuvre entière : voir l'avertissement E.4)**
```
uv run translate-factory prepass wpilot --concurrency 4
```
Relever : entités, décisions, collisions résiduelles, incohérences composées, résumés bornés, entités
**non décidées** (webui, écran Bible). Un run `prepass-wpilot` apparaît dans `llm_calls`.

**E.4 Traduction : `bench` (== traduction complète pour 20 chapitres)**
```
uv run translate-factory bench wpilot --sample-size 20 --probe-size 5
uv run translate-factory export wpilot
```
Avec 20 chapitres, l'échantillon est l'œuvre entière. Sans `--witness` (voir E.0.2). Relever le bilan :
segments, acceptés/flaggés/réparations, coût, durée, extrapolation, avertissements de contamination.
**Piège** : pour un échantillon plus petit que l'œuvre, `bench` retient la fenêtre contiguë qui couvre
le mieux les strates — pas forcément les premiers chapitres — alors que `prepass --chapters N` borne la
bible aux N premiers. **Pour B et C, toujours pré-passer l'œuvre entière** avant un `bench` partiel :
```
uv run translate-factory prepass wpilot-en --concurrency 4
uv run translate-factory bench wpilot-en --sample-size 5 --probe-size 0
uv run translate-factory ingest "artifacts/export/<epub français de wpilot>" --work-id wpilot-fr --source-lang fr --target-lang en
uv run translate-factory prepass wpilot-fr --concurrency 4
uv run translate-factory bench wpilot-fr --sample-size 3 --probe-size 0
```
Lancer B et C **après** A : C dépend de l'export de A, et un premier échec de A économise B et C.

**E.5 Relevé chiffré** (lecture seule)
```
uv run python scripts/pilot_report.py wpilot
```
Imprime : appels/jetons/USD par run et rôle (**part du juge**, à comparer au modèle d'`architecture.md`
§13 ; les modèles hors carte du SDK coûtent 0 $ — les **jetons** font foi), statuts de traduction par
segment, et la **vérification V-8a** (toutes les passes de juge portent `issue_keys` ; code retour 1
sinon). À consigner dans la CHECKLIST : coût réel, durée, part du juge, taux de `flagged`.

**E.6 Jeu annoté — procédure intérimaire (V-16 absent)**
1. Fixer avant de regarder une sortie du juge : chaque **chapitre** va en `dev` ou `test` par
   `sha256(chapter_id) mod 2` (pas de fuite de contexte entre jeux) ; ≥ 30 segments par moitié,
   stratifiés par `evaluation.bench.segment_stratum` (dialogue, action, poésie, système, lore).
2. Annoter en **aveugle** (ni statut, ni issues, ni confiance du juge visibles) sur le JSONL bilingue de
   l'export, avec la grille MQM de `judge.md` : par segment `human` ∈ `accepted | flagged | repair` et
   les issues `(catégorie, sévérité, extrait)`.
3. Fusion vers le format de `calibrate` (issues du juge, `confidence`, `checks` lus dans `qa_results`) :
   **à faire par V-16** — ne pas annoter à grande échelle avant que l'export et la fusion existent.

**E.7 Mesure ratio zh→en (déjà faite le 27/10, sans LLM)** : `scripts` locaux, sortie
`artifacts/probes/example-zh-en/ratio_chapters.jsonl` (ignoré par git) ; verdict et chiffres : §6.1 H5.

**E.8 Sortie de J1 (go J2)** : V-8a vérifié ; coût/durée/extrapolation et part du juge consignés ;
0 job en échec, 0 `LlmTruncatedError` non résolue ; fumée E2E en→fr et fr→en passée ; V-16 livré puis jeu
annoté ≥ 60 segments (30 dev + 30 test) constitué, dont l'œuvre témoin.

**E.9 Stage 1 — évaluation « réparation ciblée » vs « re-traduction » (opérateur, 29/10)**
Projet d'évaluation, pas un patch pipeline (E.17.4 bis : aucune constante de routage ne bouge).
1. **Échantillon** : 50 segments publiés en traduction française — passages denses en culture
   (notes de risque du pré-passe : chengyu, formules de politesse, appels de personnages) et
   passages jugés les plus difficiles par le juge ; passages triviaux exclus. Découpage dev/test
   par la règle figée `sha256(chapter_id) mod 2`, chaque moitié ≥ 3.
2. **Routes** : pour chaque segment, la route « réparation ciblée » (repair.md + issues du juge
   + contrôles en échec, `repair_window`, rôle `translator`) et la « re-traduction depuis le
   début » (analyse de scène + `translate_window`, même modèle et même contexte assemblé) ;
   la sortie publiée sert de ligne de base. Tous les jets sont journalisés
   (`run_id=repair-eval-<œuvre>`, clés ID/empreintes).
3. **Score** : `anthropic/claude-sonnet-5.5` seul, juge de référence (E.17.4 quater), grille
   MQM de `judge.md` avec contexte (guide de style, résumés, entités, fenêtre) ; verdicts H1-H4
   dérivés mécaniquement (E.17.4 bis) ; rejet dès un test en échec.
4. **Acceptation** : seuils de `judge.md` (E.17.4 ter) ; si les seuils ne sont pas atteints,
   itérer sur `judge.md` sur décision d'opérateur et re-calibrer — jamais dans le code.
5. **Livrables** : rapport (`artifacts/eval/repair-eval-<œuvre>.md` + `.json`) avec les 50
   segments, les jets LLM, les scores, les hypothèses rejetées et l'arbitrage chiffré final
   (taux de rejet, victoires appariées, score de gravité) ; extrait de `judge.md` si des seuils
   ont bougé ; trace complète `llm_calls` (rôles, modèles, versions de prompt, clés).