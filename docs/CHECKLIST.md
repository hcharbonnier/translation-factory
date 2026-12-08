# Checklist d'avancement — état consolidé au 08/12/2026

Checklist **unique** du projet. Elle absorbe `CHECKLIST-migration-litellm.md` (supprimée le
27/10) et suit le **plan unique** `docs/plan.md` (qui remplace `plan-qualite-pipeline.md`,
`plan-validation-hypotheses.md` et `plan-nommage-entites.md`). Le détail des décisions est dans
`docs/plan.md` et `docs/rapport.md` ; cette page ne porte que l'**état**.

Convention : `- [x]` fait · `- [ ]` à faire · `- [!]` alerte. Preuve = code + test présents.
Les identifiants (`B-6`, `J2`, `V-8a`, `H11`…) renvoient à `docs/plan.md`.

Reference de reconciliation au 08/12/2026 : HEAD `dd59fa6` (= `main` = `litellm`, merge de
`feat/series-multiarc-final`) ; l'ancienne branche `master` a ete supprimee (aucun commit
unique) et `main` a d'abord ete creee a `b701d59` depuis `litellm`. L'image deployee est
`translation-factory:litellm-6476e82` (id
`sha256:4bee3c938f2b37bde8cfed1b30a1f85db13b48b92305f3322c34f1843a3d3cb1`), qui remplace
`litellm-69ed523` ; `tf-web` sain, HTTP 200 ; point de rollback `tf-web-prev-69ed523` ;
sauvegarde pre-deploiement `integrity_check=ok` ; `open-webui` et `cloudflared` intacts ;
detail §20 (deploiement `69ed523`) et §21 (session post-deploiement). Les compteurs de tests
ci-dessous sont la mesure distante `ai` a `72683ab` (avant correction), puis la suite complete
a `69ed523` (apres correction), puis a `6476e82` (§21) ; les verifications des lots du 08/12
sont citees en §19.
Chemin par defaut SQLite, mesure `ai` a `6476e82` : **3483 passes, 2 skips, 0 echec** en
132,48 s ; a `69ed523` : **3470 passes, 2 skips, 5 warnings, 0 echec** en 163,09 s ; a
`72683ab` (avant correction) : **3458 passes, 2 skips, 1 echec**
(`test_inline_tag_regex_inventory_is_not_divergent`, corrige test-only).
Les 2 skips sont les skips attendus du chemin SQLite
(`tests/unit/test_generic.py::test_target_language_id_with_real_lingua`, module
optionnel `lingua` non disponible ; `tests/unit/test_migrate.py::test_upgrade_schema_on_postgresql`,
`FACTORY_TEST_PG_URL` absent, ce test ne tourne que sur le chemin PostgreSQL).
`mypy` (**209 fichiers source**) et `ruff check src tests` propres a `69ed523`, et propres a
`6476e82` (§21) ; webui `npm test` sur `ai` (**201 tests**) et `npm run build` OK. Detail de
la regression et du deploiement en §20 ; session post-deploiement en §21.
Flaky corrige le 29/10 :
`test_stop_active_refuses_unconfirmed_conflicts_over_api` (événement `held` partagé jamais
re-nettoyé entre deux attentes — course sur le statut `running` sous charge). *(Piège
méthodologique avéré à trois reprises : un handover « non committé » décrivait un état déjà
committé — toujours re-vérifier l'état git et le compteur au rejeu.)*

`ruff` est propre a `6476e82` (`uv run ruff check src tests`, §21).

Chemin PostgreSQL (`FACTORY_TEST_PG_URL` sur PostgreSQL 16) : **1815 tests verts, 0 skip**
(mesure PostgreSQL du 02/12, ligne distincte ; detail §10).

## 0. Transversal (permanent)

- [x] Non-régression : suite complète, mypy strict, ruff à chaque lot
- [x] Logs backend sur stdout (`configure_logging`, `FACTORY_LOG_LEVEL`) — 23/10
- [x] Invariants 1–9 tenus (clés d'idempotence sur IDs/versions, bible append-only, `llm_calls`
      complets, séparation juge/traducteur, invalidation par hash) — vérifié 22/10 ; invariant 5
      requalifié en responsabilité admin (D-M9) ; invariant 6 renforcé par l'empreinte de contenu
      des prompts (27/10)
- [x] Règle multilingue : aucune règle linguistique codée en dur hors `factory/languages.py`
      (exemption `fr` des libellés d'export levée à E-4 : `chapter_label`/`glossary_label`/
      `notes_label`/`description_template` par profil)
- [x] Invariant 8 **bouclé et J8 terminé** (G-1 → G-4, 06/11) : audit → invalidation ciblée →
      re-traduction → ré-audit, borné et persisté ; dérive stylistique, tu/vous et noms à date et
      par segment ; seuls les `blocking` localisés rouvrent ; `AGENTS.md` mis à jour
- [!] Sauvegarde planifiee : automatisation SQLite installee au niveau utilisateur sur `ai`
      (`<remote-workspace>/translation-factory-data/backup_sqlite.sh`, cron `15 3 * * *`,
      `Connection.backup()` en ligne, `integrity_check=ok`, retention 14 jours, journal
      `backups/backup.log`) ; les unites systemd livrees restent **non installees** (pas de
      sudo general ; unites orientees PostgreSQL incompatibles avec la production SQLite) —
      blocage documente, pas un defaut de code. Drill natif fait 02/12, voir section 10.

## 1. Socle pipeline — terminé (M0–M5, 15–16/10)

- [x] **M0 Ingestion / IR** : parser TXT+EPUB, normalizer, cleaner, segmenter (IDs stables
      `w{œuvre}.c{chap}.p{i}`), arcs, rapport d'anomalies ; multilingue (encodage déterministe,
      replis « jamais 0 chapitre », `--chapter-regex`, volumes, assistant LLM de règle) — 15–21/10
- [x] **M1 Pré-passe / bible** : map-reduce, réduction + validations LLM, nomenclature, guide de
      style, résumés arc/œuvre, relecture `reviewer` + conseil loté, gel `runs` versionné — 15/10,
      durcissements 19–21/10
- [x] **M2 Traduction / QA** : alias index Aho-Corasick, contexte assemblé (préfixe stable,
      `context_hash`), analyse de scène, traduction segmentée, QA déterministe, juge MQM, routage,
      réparation ciblée (max 2), banc d'essai — 15/10
- [x] **M5 Export** : typographie par profil, EPUB reconstruit, glossaire optionnel, JSONL
      bilingue, idempotence testée — 16/10
- [x] **Multilingue** : profils `zh-s`/`zh-t`/`ja`/`fr`/`en` + repli `other`, migration `0004`,
      nomenclature par profil, ratios par paire (`RATIO_BOUNDS`) — 16–19/10
- [x] **C1–C2 (SOTA)** : alias/fusions, résumés, coûts réels + budget, contrôle des termes
      flexionné, matrice d'appel ; juge MQM multi-passes + calibration κ, routage adaptatif,
      détection d'omission, bench stratifié + piège de contamination — 18/10

## 2. Nommage des entités — livré 27/10 (`N1`…`N9`), étendu D-N10/D-N11

- [x] **N1** plus de non-décision persistée (`decide()` sans repli identité)
- [x] **N2** rôle `namer` (optionnel, repli `analyst`), `prepass/naming.py`, `prompts/v5/namer.md`,
      bascule `prompts_version = "v5"` (N9)
- [x] **N3** revue à couverture complète, routage par risque `needs_council`, collisions résolues,
      `human`/`inherited` jamais relus
- [x] **N4** entités composées (`prepass/composition.py`, motif (v), bilan `composite_issue_count`)
- [x] **N5** colonne `term_decisions.confidence` (migration `0020`), repli de reprise pré-0020
- [x] **N6** webui : colonnes stratégie/confiance, filtres, indicateur non décidées, actions en
      masse (ratification des propositions, nommage des non décidées), carte-guide `namer`
- [x] **N7** `rename-entities` (job `rename`, CLI, aperçu borne haute, invalidation)
- [x] **N8/N9** docs (`architecture.md` §6 en trois niveaux, `rapport.md` D-N1…D-N11, `AGENTS.md`)
- [x] B5 résiduel (revue au-delà de `TOP_N`, résolution des collisions) clos par N3
- [x] **Jeu annote de noms propres par paire** (zh->fr) **livre le 02/12** :
      `tests/fixtures/naming/zh-fr.jsonl` (108 candidats : wpilot 80 plafonnes aux entites les
      plus frequentes, wwitness 28) ; extraction deterministe (alias/Aho-Corasick), un seul
      annotateur proxy `anthropic/claude-sonnet-5.5` (D-P2, **machine** : accord inter-modeles,
      pas verite humaine) ; schema `tests/unit/test_naming_fixture.py` (JSON canonique ASCII/LF,
      unicite, enums) ; generateur `scripts/build_naming_set.py`
- [x] **Protocole d'evaluation du nommage** : ablations (a)->(d) **mesurees le 02/12/2026**
      sur le jeu annote (`scripts/eval_naming_ablations.py`, artefact
      `artifacts/naming-ablation/results.json`) -> `docs/plan.md` section 7, J1. 104 noms notes
      (4 `ambiguous` exclus), etiquettes machine d'un seul annotateur proxy. Exactitude de
      traitement : (a) repli identite 15.4 % et 108 replis non traces -> ECHEC du critere ;
      (b) mecanique seule 17.3 %, 0 repli -> PASS ; (c) namer 97.1 %, 108/108 decides, 5 appels,
      0.0222 USD -> PASS ; (d) + conseil 97.1 %, 108/108 decides, 8 appels, 0.0190 USD -> PASS.
      Cout total 0.04123 USD. Modeles de mesure (substitution uniquement, config de production
      inchangee) : namer `deepseek/deepseek-v4.1-flash-1017`, reviewer `z-ai/glm-5.3-flash`,
      council `xiaomi/mimo-v2.6-pro` ; `qwen/qwen3.8-flash` a echoue en rate limit. Separation
      des modeles : etiquettes d'or du proxy `sonnet-5.5`, predictions (c)/(d) deepseek/glm/mimo,
      sans recouvrement ; matrice (c)/(d) : 88 translate->translate, 0 translate->keep,
      13 keep->keep, 3 keep->translate. (a) est un contrefactuel de mesure, jamais persiste par
      la production (D-N1). **Caveat ferme le 05/12/2026 (D-N11)** : la pre-passe normale ne
      persiste plus aucune decision mecanique et donne au namer tout le perimetre, avec les
      candidats bornes et la politique de noms contraignante ; (c) et (d) decrivent desormais
      le comportement de production, (c) litteral restant l'etat historique mesure (0 appel).

## 3. Qualité du pipeline — lots A et B (livrés en grande partie)

### 3.1 Lot A — corrections de correction : **livré** (27/10)

- [x] **A-1** `context_hash` couvre alias, noyau et textes de résumés ; `CONTEXT_RENDER_VERSION = 3` ;
      `_prev_summary`/`_last_translated` factorisés — `test_context_hash_coverage.py`,
      `test_continuity.py`
- [x] **A-2** `core_limit` câblé — `test_assembler.py`
- [x] **A-3** alignement validé à la source (doublons/IDs inventés filtrés, rappel ciblé des
      manquants) — `test_translation_pipeline.py`
- [x] **A-4** couture du dernier lot + cascade bornée (`BookWorkflow`) — `test_book_workflow.py`
- [x] **A-5** budget `seam-*` agrégé, `BudgetExceeded` non retryable
- [x] **A-6** seconde chance : statut publié, marge `second_chance_min_gain`, `reasoning_effort`
- [x] **A-6 reste** : marge mesuree le 02/12/2026 (A/B apparie, 23 fenetres wpilot+wwitness,
  juge substitue `deepseek/deepseek-v4.1-flash-1017` `thinking:off` car `qwen/qwen3.8-flash`
  inutilisable). Gain MQM brut moyen +0,0097 (IC95 -0,0113..+0,0292), 15 hausses / 8 baisses
  (signe bilateral p=0,21), 0 egalite. A `min_gain`=0,05 la porte ne selectionne aucune
  fenetre (0/23, gain realise 0) ; 4 fenetres depassent +0,05 en score seul mais 3 retombent
  en verdict `repair` et 1 perd un segment accepte (ordre rang -> acceptes -> score). Le seuil
  n'est donc pas le verrou sur ces donnees : 0,05 est conserve comme pre-enregistre, sans
  preuve qu'il soit trop bas ou trop haut ; requalifier le candidat seconde chance avant
  toute ouverture par defaut. Detail : `artifacts/sc-gate-results.json`.
  Le defaut `second_chance_enabled` reste **false** ; aucune activation par defaut n'est decidee.
- [x] **A-7** hygiène (`extract.md`, docstring, paramètre `source`, tie-break `(attempt, id)`)
- [x] **A-8** dégradations visibles au bilan (`variant_pairs_dropped`, `unfound_forms`,
      `profile_fallbacks`, `seam_skipped`) — `test_degradations.py`
- [x] **D-1** anti-spoiler à date : alias, entités, décisions filtrés par
      `from_chapter`/`first_chapter`/`revealed_at_chapter`/`valid_from_chapter` ; lien `alias_of`
      daté consommé dans le rendu et l'index (J6) - `test_alias_anti_spoiler.py`
- [x] **F-3** type de segment rendu `[id|type]`

### 3.2 Lot B — QA SOTA

- [x] **B-1** prompt du juge v5 (six axes, barème, contre-exemples, `quote`, confiance ancrée) —
      `test_judge_prompt_v5.py`
- [x] **B-2** score MQM normalisé par volume source, `SCORE_VERSION = "mqm1-window"`, migration
      `0021` — `test_routing.py`, `test_migrate.py`
- [x] **B-3** verdict par segment, `sc_targets` focalisés, statut épinglé, `is_better` par nombre
      d'acceptés, `SEGMENT_SCORE_VERSION = "mqm1-segment"` — `test_routing.py`, `test_review.py`
- [x] **B-4** agrégation sans perte (clé sans sévérité, plancher `critical`, marquage élargi,
      `fallback_severity`), passe de confirmation `judge_confirm.md`, amorces réordonnées,
      `JUDGE_PASSES_MAX = 10` — `test_judge.py`, `test_judge_guard.py`
- [x] **B-5** contrôles génériques `qa/generic.py` (7 contrôles), rapidfuzz `3.14.6`, lingua
      optionnel `2.2.0`, `LanguageProfile.script`, seuils `generic_*` — `test_generic.py`
- [x] **B-6 (gradation)** `DeterministicCheck.severity` (`blocking`/`warning`), `route()` ne répare
      que sur `blocking`
- [x] **Doctrine de gradation (plan §2.2) appliquée le 29/10** : `copy_of_source` et
      `target_language_id` requalifiés en `warning` jusqu'à `V-13` (faux positifs non mesurés par
      aucune sonde) ; **30/10 (V-13)** : `copy_of_source` **promu `blocking`** (verdict `ok`
      avec données : 20 chapitres zh↔en réels, 0 FP/0 FN, témoin sain) ; `target_language_id`
      reste `warning` — `lingua` absent de la mesure, aucune promotion sans données
- [x] **B-9 (partiel)** `check_tu_vous` par segment, règles à date — `test_tu_vous_cases.py`
- [x] Dette résorbée (01/12) : `qa_results.checks` encodage canonique (`db/qa_payload.py`,
      écriture JSON native, lecteurs unifiés)

## 4. Feuille de route restante (suit `docs/plan.md` §5)

### J1 — Prérequis de mesure *(bloque la suite)*

- [x] **V-8a** `JudgePass.issue_keys` persiste les clés d'issues par passe `(segment_id, category,
      severity)` (triées, dédupliquées, sans description ; `None` = ligne d'avant V-8a, `()` = aucun
      défaut ; absent de `to_dict()` si `None`) — 27/10 · preuve : `tests/unit/test_judge_batching.py`
      (`test_pass_provenance_records_issue_keys_per_pass`, `test_pass_without_issue_keys_stays_readable`)
- [x] Tags de baseline (annotés, 27/10) : `baseline-0-pre-qualite` → `bc03800` (état « 0 », avant le plan qualité) et `baseline-ab-v8a` → `aeed2ca` (A + B-1…B-5 + V-8a, point de départ du pilote)
- [x] **Décisions du pilote prises le 27/10** (plan Annexe E.0) : envoi du texte à OpenRouter accepté
      (confidentialité du compte à vérifier par l'opérateur) ; œuvre `example/` seule (A zh→fr 20 ch.,
      B en→fr, C fr→en) sans témoin de contamination ; modèles imposés xiaomi/mimo-v2.6-pro·flash,
      deepseek/deepseek-v4.1-flash-1017, qwen/qwen3.8-flash, z-ai/glm-5.3-flash ; `budget_usd` = 10
      puis **levé à 1000 le 29/10 soir** (décision opérateur : le coût réel OpenRouter n'a pas
      d'importance)
- [x] Environnement du pilote prêt (27/10) : `pilot.db` (ignorée par git), `scripts/pilot_setup.py`
      (backend, 5 modèles, 10 rôles, réglages ; `config_ready` vrai), œuvre `wpilot` ingérée
      (20 chapitres, 990 segments, 52 285 caractères)
- [x] **Pilote A (zh→fr)** exécuté le 28–29/10 : `prepass` → `bench --sample-size 20 --probe-size 5`
      → `export` → `pilot_report.py` — résultats §13 ; coût du **juge séparé** (79,2 % des jetons)
- [x] **Fumée E2E non-chinoise B (en→fr) et C (fr→en)** (plan Annexe E.2/E.4) — 28–29/10, résultats
      §13 ; crédits ingérés comme récit observés sur B (E-5b, §13)
- [x] **Jeu annoté** ≥ 60 segments par paire (30 dev + 30 test), aveugle, grille MQM commune,
      stratifié, **dont une œuvre peu diffusée** — témoin disponible : `example/unseen text/`
      (« The Silent Scream », versions `zh` et `en`, 29/10) — **constitué le 29/10 soir** :
      témoin zh ingéré en œuvre `wwitness` (3 chapitres via règle `^第(一|二|三)个展厅`,
      143 segments, bible v6 gelée — l'échec d'extraction `register='surnaturel'` a été l'occasion
      des correctifs D-P1) ; banc zh→fr du témoin terminé ; jeu paire zh→fr = **39 dev + 61 test**
      (feuilles `wpilot` 60 + `wwitness` 40, plis `sha256(chapter_id) mod 2`) rempli par le proxy
      `anthropic/claude-sonnet-5.5` (D-P2 — **étiquettes validées par l'opérateur le 29/10** :
      11 accepted / 71 flagged / 18 repair), fusion `annotate-merge` + `calibrate` :
      **κ = 0.169 (dev, seuil suggéré 0.75)** / **κ = 0.357 (test, seuil suggéré 0.85)** contre
      0.60 opérationnel, exactitude 0.69 / 0.74 — accord inter-modèles (délégation D-P2
      validée), pas juge/humain
      - Correctif de fond trouvé à cette occasion : la fusion V-16 lisait la QA **par ligne**
        alors que `_persist_qa` ancre **une paire par fenêtre** sur la première ligne publiée
        (résolution par `context_hash`, BF-10) — mutualisée dans
        `persist.qa_rows_for_translation` et restreinte au segment (B-3). Sans elle, les lignes
        non-ancrées lisaient `issues=[] / confidence=0.0` et κ = 0 était artefactuel.
- [x] Mesure `ratio_calibration` zh→en sur `example/` (via V-11, local, jamais versionné) — 27/10 : **`alert`**, 20/20 chapitres signalés par les bornes par défaut (ratio observé 4,20–4,84), bornes proposées cjk 4,21–4,84 ; ne calibre pas zh→fr (plan §6.1 H5)
- [x] Mesure `ratio_calibration` zh->fr, en->fr et fr->en (02/12, sans LLM) : premiere mesure
      zh->fr, sur les traductions publiees et les EPUB apparies. wpilot zh->fr 0/990 FP par
      segment et 0/20 FP par chapitre ; wwitness zh->fr 1/143 FP (0,7 %) et 0/3 FP ; wpilot-en
      en->fr 0/20 FP ; wpilot-fr fr->en 0/20 FP ; verdict `ok` partout (seuil pre-enregistre
      FP <= 5 % par paire mesuree). Bornes en vigueur : `RATIO_BOUNDS` zh->fr pour zh->fr
      (narration 1,58-6,53), familles de scripts (latin 0,4-3,0) pour en<->fr ; les quantiles
      proposes restent une proposition (FP propose 1,1 % wpilot segments, 2,8 % wwitness
      segments). Rapports : `artifacts/probes/<work>/2026-12-02.json` et
      `artifacts-seg/probes/<work>/2026-12-02.json`. Limites : les FP sont mesures sur des
      sorties machine publiees, pas sur une reference humaine ; au niveau chapitre, zh->fr
      n'exerce que les bornes narration (la sonde mappe chaque enregistrement en NARRATION)
- [x] **V-16** outil de constitution du jeu annoté — **livré le 29/10** :
      `evaluation/annotation.py` + CLI `annotate-export` (feuille aveugle : échantillon stratifié
      déterministe par type de segment sur les lignes publiées, découpage dev/test
      `sha256(chapter_id) mod 2` fixé à l'export, aucun signal machine) et `annotate-merge`
      (fusion des décisions humaines avec issues/confiance/contrôles persistés au format de
      `calibrate`, deux fichiers dev/test) — `tests/unit/test_annotation.py`
- [x] `scripts/pilot_report.py` : bilan en lecture seule (coûts/jetons par run et rôle, statuts, provenance V-8a) — 27/10

### J2 — Clôture du lot B *(terminé le 30/10)*

- [x] **B-6 reste** — 29/10 : collecte exhaustive par contrôle (`segment_ids` complets,
      `details` bornés à 5 fragments + reliquat compté — `test_deterministic.py`) ; **re-juge
      renforcé** (10 passes) avant `flagged`, déclenché par le **désaccord inter-passes** sur la
      présence d'un défaut `major+` (`qa.judge.interpass_disagreement`, `JudgePass.issue_keys`)
      — jamais la confiance auto-déclarée (H9) ; seuil **fixé avant mesure** : `1/3`
      (`Settings.judge_disagreement_rejudge`, plan §6.3) — `test_judge.py`,
      `test_translation_pipeline.py`. Étendu en revue aux **deux autres portes** qui publient un
      verdict : seconde chance différée (`_run_second_chance_phase`) et re-traduction ciblée
      (`retranslate_segments`) — mêmes garde-fous (une seule bascule, jamais `repair`)
- [x] **B-7** contexte étendu du juge — 30/10 : `build_judge_messages` porte **arc**
      (`blocks[1]`), **continuité** (`blocks[3]`) et **scène compacte**
      (`judge_scene_block` : registre + locuteurs du lot, restreinte aux segments
      du lot, muette si l'analyse n'a rien à dire) en tête de chaque message,
      avant fenêtre et candidat, dans l'ordre des blocs variables du traducteur ;
      `slice_context` garde arc/continuité par lot (inchangé) et la scène est
      filtrée par lot ; `plan_judge_batches` compte la scène (registre dans
      `base_input`, locuteurs dans le poids de chaque segment, `JUDGE_STRUCTURED_REQUEST_TOKENS`
      inchangé) et son empreinte + `JUDGE_MESSAGE_VERSION = 2` entrent dans les
      clés (`judge_key`, clé du plan) : tout verdict de l'ancien format est
      re-jugé, jamais servi depuis le cache (invariant 6) ; branché sur les
      portes qui ont la scène sous la main (boucle QA du chapitre, seconde
      chance via `candidate.scene` ; retouche mono-segment et re-traduction
      ciblée restent sans scène — `None` ≡ scène muette) ; `judge.md` **non
      édité** (E.17.4 ter : décision opérateur — sa ligne « Entrée » ne cite
      pas les nouveaux blocs, à rafraîchir à l'occasion d'une re-calibration) ;
      `plan_judge_batches` sans scène = plan inchangé ; rapports Stage 1
      re-dérivables gratis (clés `repair-eval-score` inchangées, servies depuis
      le cache) — `test_judge.py` (6 tests B-7), `test_judge_batching.py`
      (2 tests)
- [x] **B-8** calibration (dev/test, `ThresholdSet` daté estampillé sur `qa_results`, garde de
      capacité du juge, précision de la confirmation H15) — **30/10** :
      `calibration.sweep_thresholds` rejoue les **quatre décideurs** (poids MQM, seuil d'échec,
      seuil de confiance, mode de confirmation reconstruit depuis les votes V-8a : `actuel` /
      `plancher` / `majorité`) sur **dev** (2 205 candidats, grilles pré-enregistrées),
      `replay_agreement` évalue sur **test** ; la décision de rejeu est une règle MQM
      paramétrée (escalade `repair` = pénalité ≥ seuil d'échec), documentée contre la règle
      opérationnelle `route` (κ de base 0,006 sur dev au seuil 0,6 — la confiance 0,6
      opérationnelle n'est pas calibrée, A12). Résultat zh→fr : meilleur candidat
      poids **25/5/1/0**, seuil d'échec **5**, confiance **0,75**, mode `actuel` —
      κ dev **0,169** (exactitude 0,69), κ test **0,302** (exactitude 0,62) ;
      `confirmation_precision` (H15) : mécanisme quasi inexercé (0 confirmé, 1 infirmé sur
      100 segments — registre H15 ◐) ; `capacity_verdict` : **garde de capacité refuse le
      rôle `judge` pour zh→fr** (κ 0,302 < `Settings.judge_kappa_min` 0,6 pré-enregistré)
      — contrôle humain requis, le juge n'est pas éligible à porter le routage seul ;
      `ThresholdSet` daté écrit (`ts-2026-10-30-…`, `threshold_set_from_values` =
      même empreinte que le jeu courant) → `artifacts/annotations/zh-fr.thresholds.json` ;
      application **manuelle** des valeurs (doctrine §2.1, règle opérationnelle inchangée) ;
      `generic_*` hors balayage (figés par V-13) — `test_calibration.py`, `test_thresholds.py`
- [x] **B-9 reste** — 30/10, **politique de calibration à trois niveaux (revue 03/12)** :
      `check_ratio` applique (1) les bornes mesurées de la paire (`RATIO_BOUNDS`, zh→fr
      inchangé, bornes par type de segment, état `pair`) ; (2) hors paire calibrée, les
      défauts génériques de la **famille de scripts du source** (`LanguageProfile.ratio_bounds`,
      pré-enregistrées 30/10, han (0.5, 6.0) / latin (0.4, 3.0)), état `default` explicitement
      non calibré, `warning` seulement — aucune paire n'exige son corpus pour tourner, `ja->fr`
      reste `default` sans blocage ; (3) à partir de `RATIO_ONLINE_MIN_SAMPLES = 30` segments
      **mesurés** (plancher de longueur source appliqué), des bornes **en ligne**
      `median*0.4 .. median*3.0` élargies aux bornes de famille (`min`/`max`, au moins aussi
      permissives), état `online` avec provenance (`samples`, `median`, `bounds`,
      `source_family`, jamais de texte brut) ; le plancher de longueur source
      (`ratio_min_source_chars` : 10 han / 30 latin) exclut les segments courts — ni mesurés ni
      comptés dans le seuil ; les bornes proposées par la sonde (V-7) restent consultatives
      (re-mesuré 30/10 sur `example/` zh→en : **0/20 FP** vs 20/20 avec le repli 0,5–3,0),
      `zh→fr` calibré inchangé ;
      `check_numbers` à **frontières** (`(?<!\d)…(?!\d)` — plus de sous-chaîne « 12 »/« 123 »),
      **séparateurs de groupement** par profil (« 10 000 » ↔ « 10,000 »), **numéraux chinois**
      via `chinese_to_int` (unité 十/百/千/万里, chiffres nus grammaticaux exclus, stoplist
      lexicalisée 十分/千万/万千/万岁…), table **« nombre en lettres »** optionnelle par cible
      (`number_words` fr/en + composition des chaînes : « trois cents » = 3×100,
      « quatre cent vingt » = 420), **romains canoniques** côté cible ;
      `check_dialogue_punctuation` via **`TypographyProfile` de la cible**
      (`dialogue_quotes` : `fr` « " ” », `none` couverture historique ; cible sans profil =
      inerte — autres langues avec E-1) — `test_deterministic.py`, `test_probes.py`,
      `test_languages.py`
- [x] **V-8** `reliability_table` + `ece` (seuil pré-enregistré ≤ 0,10) + sonde
      `judge_agreement` + comparaison H14 — 30/10 : votes V-8a portés au jeu annoté
      (`annotate-merge` écrit `passes` restreints au segment, périmètre B-3 ; re-fusion des
      feuilles, κ inchangés 0,169/0,357) ; **H9 confirmé** : ECE = 0,645 (dev, n = 39) /
      0,627 (test, n = 61) — confiance survendue (moyenne 0,71–0,74 pour 9–11 % d'acceptés
      réels), aucune ligne sous 0,6 ; **H14 confirmé faiblement** : désaccord balancé
      0,514/0,537 vs confiance 0,500/0,500 (précision 1,0, rappel 0,03/0,07 — les deux
      discriminateurs sont pauvres) ; `calibrate` affiche les deux sections
      — `test_calibration.py` (7 tests), `test_probes.py` (3 tests)
- [x] **V-13** banc FP/FN `copy_of_source` / `target_script` / `target_language_id` (H11) —
      30/10 : `evaluation/probes.probe_copy_of_source` (négatifs réels =
      `parallel_corpus.parallel_chapter_texts` sur deux EPUB appariés, positifs fabriqués
      cible = source, témoin épinglé `铁锈湖。 ↔ Lake Rusty.`, garde `MIN_COMPARE_CHARS`)
      ; **verdict `ok` avec données** sur les 20 chapitres zh↔en réels de `example/`
      (0 FP, 0 FN sur `copy_of_source` et `target_script` ; `target_language_id` **non
      mesuré** — `lingua` absent de l'environnement de mesure) → **`copy_of_source` promu
      `blocking`** (porte pré-enregistrée franchie, doctrine §2.2) ; `target_language_id`
      reste `warning` (aucune donnee = aucune promotion) ; **02/12 : corpus latin->latin ferme**
      (fixture `v13-latin-copy-corpus.jsonl` 0/25/50/100 %, detection 100 % et 0 % sans
      alerte, detail additif `copy_similarity`) ; decision de promotion de `target_script` /
      `target_language_id` en attente de mesure sur ce corpus - `test_probes.py`,
      `test_parallel_corpus.py`. **Activation de `lingua` (mesure a venir)** : extra optionnelle
      epinglee `lingua-language-detector==2.2.0`, installer par `uv sync --extra lingua` puis
      poser `generic_lingua_enabled=true` ; seuil par defaut mesure
      `generic_lingua_min_confidence=0,5` (jamais une dependance dure ; sans le paquet le
      controle reste inerte et signale) - `test_generic.py`
- [x] **Contamination temoin (02/12)** : `wwitness` est un temoin peu diffuse, cree apres la
      coupure d'entrainement des modeles (declaration operateur du 02/12/2026). Sondes
      `evaluation/contamination.py` sur 5 segments (echantillon stratifie de l'oeuvre entiere) :
      reconstruction des noms masques 0 %, chute de confiance sur entites substituees +0,10,
      aucun avertissement ; `wpilot` (non temoin, contraste) : reconstruction 0 %, chute +0,00.
      Ce resultat ne mesure que ces 5 sondes : il n'etablit pas l'absence de contamination
      au-dela. Rapports : `artifacts/probes-ratio-contamination/contamination-wwitness.json`,
      `contamination-wpilot.json`. Limites : le juge configure `qwen/qwen3.8-flash` n'a pas pu
      etre utilise (>10 min/appel, erreurs) ; les sondes ont tourne avec
      `deepseek/deepseek-v4.1-flash-1017` et 1 passe, dans la copie DB seulement ; le banc
      lui-meme n'a pas termine, la mesure vient de `run_contamination_probe` avec le meme
      echantillonnage, pas de la sortie du banc ; 5 sondes ne prouvent pas l'absence de
      contamination
- [x] `ThresholdSet` (partiel) — 29/10 : migration `0022` `qa_results.threshold_set`,
      `qa/thresholds.py` (identifiant `ts-AAAA-MM-JJ-<empreinte>`, empreinte SHA-256 des valeurs),
      estampille posée sur **toutes** les écritures QA ; **date de fixation**
      `Settings.thresholds_fixed_at` (pré-enregistrée 27/10) ; chaque valeur lue à sa source
      unique. 30/10 : **jeux datés écrits par B-8** — `threshold_set_from_values` (même
      empreinte que le jeu courant) + artefact `zh-fr.thresholds.json` portant le jeu candidat.
      **Reste** : constantes de routage (`routing.py`) → `Settings` — `test_thresholds.py`
- [x] **Décisions opérateur du 30/10 (plan §4.5 D-J1…D-J4)** : juge basculé sur
      `openai/gpt-6.1-sol` (`pilot_setup`, familles respectées ≠ translator ≠ annotateur) ;
      ligne « Entrée » de `judge.md` rafraîchie (blocs B-7, grille et seuils inchangés) ;
      proxy `claude-sonnet-5.5` = relecture de référence du jeu annoté (D-P2 étendue).
      **Incident `max_token` (30/10, résolu)** : un re-run de `pilot_setup` a posé les
      `max_token` du script sur des rôles historiquement dépourvus → specs de rôle changés
      → **tout l'espace de clés d'idempotence du corpus divergeait** (scènes/traductions non
      rejouables, `context_hash` non reproduit). Restauration des specs historiques
      (`max_token = NULL`, sauf rôle `judge`) + **garde anti-re-clé** dans `pilot_setup`
      (un modèle enregistré / un rôle assigné au même modèle est conservé tel quel ; seul
      un changement de modèle réassigne). Correctif passerelle associé :
      `_request_temperature` (famille GPT-5+ raisonnante = `temperature=1` seule —
      `UnsupportedParamsError` vérifié fournisseur réel ; `test_llm_client.py`).
      **Piège documenté** : les clés de scène portent le prompt **formaté**
      (`_format_prompts`, placeholders de langues), jamais le fichier brut.
      **Mesure de capacité du nouveau juge (30/10, re-juge complet des deux œuvres,
      jeu reconstruit)** : κ dev **0,168** / κ test **0,127** — **la garde refuse aussi
      `gpt-6.1-sol`** (κ < 0,6) ; le balayage B-8 retient les valeurs opérationnelles
      (25/5/1/0, échec 10, confiance 0,6) — D-J2 sans objet. Arbitrage opérateur ouvert
      (contrôle humain / autre modèle / relecture humaine du jeu — κ inter-modèles).
      **D-J5 (30/10)** : garde abaissée à **0,35** (configurable/modifiable admin,
      `SETTING_SCHEMAS`), rôle `judge` revenu à `deepseek` ; **re-mesure fraîche
      (messages B-7 + judge.md courants)** : κ dev 0,168 / test 0,127–0,149 —
      **deepseek refusé lui aussi** en l'état ; le **juge seul** donne κ ≈ 0,00–0,02
      (il accepte quasi tout, 86 % refusés par l'humain) — les contrôles portent le
      peu d'accord. Le 0,357 du matin (état pré-B-7/pré-B-9) n'est pas reproductible.
      Points ouverts : sévérité du juge (contexte B-7) ; calibration des contrôles
      (`names` bloquant sans sonde FP ; bornes zh->fr du ratio desormais mesurees le 02/12 :
      0 FP sur 990 segments wpilot, 0,7 % sur 143 segments wwitness).
- [x] **D-J6 + banc A/B traducteur (30/10 soir, « Diagnostiquer » puis choix
      opérateur `gemini-3.1-pro-preview` / `gpt-6.1-sol`)** : re-mesure de
      `gpt-6.1-sol` sous contrôles recalibrés — **κ test 0,039** (pire que
      `deepseek` 0,203) : sa « sévérité » n'était que l'artefact des contrôles
      (`names` bloquant), ses majors tombent à côté — **aucun des deux juges
      n'est éligible** (garde 0,35), le plafond est structurel (rappel).
      **Banc A/B traducteur** livré (`evaluation/translator_ab.py` +
      CLI `translator-ab` + `proxy_annotation.fill_candidates_proxy`) : le
      candidat **est** le rôle `translator` du gateway (D-M17 — piège trouvé et
      corrigé : `translate_window` route par rôle, un swap silencieux traduisait
      avec mimo sous les clés du candidat), route réelle, étiquetage proxy E.6
      identique au jeu (clé par empreinte de texte candidat), rapport apparié
      (taux de refus, améliorations/dégradations). **Résultat wwitness (40 paires
      appariées)** : refus publiée 90 % vs candidat `gemini-3.1-pro-preview`
      95 % — **le seuil E.6 sature** (« tout minor → flagged » refuse quasi tout,
      tout traducteur confondu) ; **sur l'axe majeur gemini est meilleur** :
      `repair` 8/40 → 5/40 (−37 %, 6 réparations évitées). Le plafond de κ est
      le **seuil d'étiquetage**, pas le juge ni le traducteur. Complément wpilot
      (+60 paires) en attente       (fenêtres ~50 segments : sortie gemini tronquée,
      rejeu idempotent — `--chapters` pour cibler les denses 2/3/5/10/12).
      `test_proxy_annotation.py` (variante candidate), `test_llm_client.py`.
- [x] **D-J8 barre majeure du jeu (30/10 soir)** : `human_decision_major`
      (≥ 1 major → `repair`, mineurs informatifs) + `_machine_major` +
      `annotate-fill --rule major` + `calibrate --bar major` — re-derivation
      **gratuite** (issues proxy au cache, règle hors clé) ; jeu majeur
      `artifacts/annotations/major/` (82 acceptés / 18 repair, plus de
      saturation) ; κ `gpt-6.1-sol` dev 0,049 / **test 0,323** (garde 0,35
      frôlée à 0,03 ; rappel majeur 4/12, précision 0,57). Arbitrage ouvert :
      durcir `judge.md` (majeurs) ou garde à 0,30 — `test_proxy_annotation.py`,
      `test_calibration.py` ; **complément A/B wpilot (2,3,5 — 17 paires)** :
      étiquettes strictement identiques entre mimo et gemini (1 majeur chaque
      côté) — bilan combiné **9/57 → 6/57 majeurs** (directionnel, non décisif,
      p ≈ 0,5) : la bascule du pivot n'est pas encore établie par les données
- [x] **D-J9/D-J10 (30/10 soir)** : `judge.md` durci sur les majeurs (recherche
      active exigée — idiomes au sens, omissions/ajouts, relations, temporalité ;
      `issues` vide réservé aux minor/cosmetic) — κ dev 0,049 → **0,212**,
      κ test **inchangé 0,323** ; garde de capacité abaissée à **0,30** (D-J10,
      configurable admin) : **le rôle `judge` (`openai/gpt-6.1-sol`) est
      éligible à porter le routage zh→fr** sur la barre majeure. Extension A/B
      traducteur **terminée (01/11, bilan à 100 paires)** : wwitness 40
      (8 → 5 majeurs), wpilot 2/3/5 17 (1 → 1 identique), wpilot 1/4/6/9-20 43
      (9 → 5) — **combiné 18 → 11 (−39 %)**, 11 améliorations / 4 dégradations
      (McNemar p ≈ 0,12), 3 runs même sens, refus E.6 saturés (89 → 91).
- [x] **D-J11 bascule du pivot traducteur (01/11, plan §4.5)** : opérateur —
      `translator` = **`google/gemini-3.1-pro-preview`** (`pilot_setup`
      ROLES + enregistrement du modèle, spec mesuré au banc
      `thinking:on`, `max_token=None`). Invalidation du corpus assumée :
      23 chapitres stale (wpilot 20 + wwitness 3, spec dans le
      `context_hash`) → re-traduction au prochain passage.       Tolérance
      `[id|type]` ajoutée à `normalize_segment_id` (quirk ch. 12 du banc) ;
      `second_chance_translator` à requalifier avant ouverture du gate ;
      `budget_usd` réaligné sur D-B1 (1000, la base était retombée à 10).
      Reste en marge : sorties tronquées fenêtres denses (F-7/J3), coût réel
      gemini à extrapoler. **Premier passage de re-traduction (01/11 soir)** :
      wpilot ch. 1-3 re-traduits (172 segments gemini publiés), reprise
      **bloquée par les crédits OpenRouter épuisés** (échec du juge en QA :
      `would exceed your available credits`) — attend rechargement de la clé,
      reprise idempotente par `translate-factory translate wpilot` puis
      `wwitness`. Correctif de fond associé : rejeu SQLite de la migration
      `0011` (`jobs.progress`) dans `SQLITE_COLUMN_PATCHES` (base dev créée
      avant 0011 → `translate` plantait en « no such column ») —
      `test_db_engine.py`.
- [x] **D-J12 re-bascule pivot : glm-5.3-flash (01/11, plan §4.5)** : gemini
      hors budget à l'usage (0,30 $/chapitre de 90 segments) → pivot
      **`z-ai/glm-5.3-flash`** (`bk_…:thinking:on` — effort `medium` refusé à
      l'enregistrement, glm publie `low/high/max`) et seconde chance
      **`deepseek/deepseek-v4.1-flash-1017`** (autre famille que pivot/juge,
      garde D-M9 satisfaite ; « strictement plus fort que translator » non
      établi, gate fermé → requalification exigée avant ouverture). Arbitrage
      **coût assumé sans mesure** (glm jamais mesuré comme traducteur) ;
      gemini reste enregistré sans rôle (modèle de mesure du banc). Les 172
      segments gemini (wpilot ch. 1-3) sont re-invalidés — re-traduction
      complète du corpus dès rechargement de la clé OpenRouter (à sec).
- [x] **D-J13 juge basculé sur gemini-3.8-flash (01/11, plan §4.5)** : la QA
      multi-passes dominait la dépense (670 appels gpt = 16,79 $ pour 2,5
      chapitres vs ~0 $ pour la traduction glm) → `judge` =
      `google/gemini-3.8-flash` (`thinking:on`, `max_token:16384`, familles
      D-M9 préservées). **κ du nouveau juge non mesurée** : le `calibrate`
      du 01/11 (0,212/0,323 « éligible ») rejoue les votes `passes` gpt
      stockés (calibrateur offline) — qualification attendue du cycle
      re-traduction → ré-export des feuilles → `annotate-fill --rule major`
      → `calibrate --bar major` ; l'éligibilité D-J10 ne porte plus sur le
      juge déployé, seuils B-8 à re-vérifier. Reprise de la re-traduction
      après arrêt propre du job 26 (switch juge à chaud, BF-05 libéré).
- [x] **D-J14 juge basculé sur qwen3.8-omni-flash (01/11, plan §4.5)** :
      gemini-3.8-flash (D-J13) consomme trop de crédits → `judge` =
      `qwen/qwen3.8-omni-flash` (`thinking:on`, `max_token:16384`, profil
      raisonnement `budget_tokens`) — contraintes vérifiées (qwen ≠ z-ai
      pivot ≠ deepseek second_chance ≠ anthropic annotateur ; partage de
      famille avec le `namer` sans règle contraire). gemini-3.8-flash reste
      enregistré sans rôle. Requalification κ du nouveau juge = cycle
      complet (D-J13) ; levier de coût restant : `thinking:off`.
- [x] **D-J15 budget de raisonnement borné sur le juge (01/11, plan §4.5)** :
      incident qwen3.8-omni-flash `thinking:on` non borné — raisonnement
      12-14k tokens qui mange le plafond `max_token:16384` (JSON tronqué →
      « aucun JSON exploitable », job 29) et `issues` stringifyé
      (`list_type`, job 30). → `reasoning_budget = 4096` (API admin
      `upsert_model`, spec `budget:4096`, QA re-tirée) : JSON complet sous
      le plafond, ~60 % de raisonnement en moins. Si le relâchement de
      schéma persiste : `output_mode:json` ou coercition str→liste.
      **Révisé la même soirée** : budget = borne douce (raisonnement
      observé 7-11k malgré `budget:4096`) → **`thinking:off`** définitif
      (kill-switch D-M21, 0 token de raisonnement) —
      `…|thinking:off|max_token:16384` ; qualité sans pensée à trancher
      par le cycle κ.
- [x] **D-J16 juge basculé sur mimo-v2.6-flash (01/12 nuit, plan §4.5)** :
      `qwen3.8-omni-flash` écarté (sortie structurée non fiable à volume :
      `issues` stringifyé puis listes tronquées/malformées — 4 jobs tués) →
      `judge` = `xiaomi/mimo-v2.6-flash` (contrat « sortie structurée
      fiable » de l'extracteur, `thinking:off` natif, familles D-M9 OK) —
      spec `…|thinking:off|max_token:16384`. Coercion `issues` str→liste
      conservée (`models/qa.py`, `test_judge.py`). Requalification κ =
      cycle complet (D-J13). **Complément** : division des lots sur erreur
      de schéma (comme la troncature, `judge.py`) + juge passé en
      **`output_mode: json_schema`** (le stringifyage venait des arguments
      de tool call non contraints par grammaire) —
      `…|thinking:off|max_token:16384|output:json_schema`.
- [x] **D-J17 requalification κ du juge (03/11, opérateur, plan §4.5)** :
      cycle complet D-J13 exécuté sur le jeu **apparié à D-J8** (mêmes 100
      segments — wpilot 60 + wwitness 40, plis 39 dev / 61 test — refaits sur
      corpus glm ; labels proxy servis du cache, votes uniformisés par
      `rejudge` sur les 23 fenêtres). `mimo-v2.6-flash|thinking:off` :
      κ test **−0,084**, rappel majeur **0/11** → **PAS éligible** (garde
      0,30) ; cause = sous-déclaration de sévérité (pas d'alignement ni
      d'agrégation), `thinking:off` porté par le modèle (partagé avec
      extractor/summarizer). B-8 re-sweepé : poids `25/5/1/0`, seuil 10,
      confiance 0,75→0,80 ; ECE 0,69 (H9) ; H14/H15 sans signal. Bascule
      **`judge` = `qwen/qwen3.8-flash`** (candidat D-J16) — pensée ~15-22k
      tokens → **`max_token:32768` au rôle** (mode D-J15, 13/15 appels
      tronqués à 16384 ; `pilot_setup` ROLES mis à jour), transport
      `json_schema` conservé : κ test **−0,011**, rappel **1/11**,
      précision 1/6. **Décision opérateur : juge qwen3.8-flash retenu,
      explicitement « pas au niveau »** (historique : remplace le 02/12/2026,
      voir §9 et D-J18) — garde non franchie, verdicts
      sous contrôle humain, requalification à reprendre avec un modèle
      plus fort (seul gpt-6.1-sol qualifié à ce jour, κ 0,323 sur anciens
      textes). Jeux du 30/10 archivés (`artifacts/annotations-archive-
      20261030/`, hors git).
- [x] **D-J18 / D-J19 juge de substitution et requalification (02/12/2026,
      plan §4.5)** : le juge configure `qwen/qwen3.8-flash` est
      **operationnellement inutilisable** (600-850 s par appel, erreurs
      repetees) ; role bascule en base principale le 02/12/2026 a 13:20
      (sauvegarde prealable
      `archive/pilot-pre-judge-change-20261202.db`, juge qwen). Requalification
      faite avec `deepseek/deepseek-v4.1-flash-1017` (thinking off,
      `max_token:32768`, `output_mode:json_schema`, 1 passe par lot) dans une
      **copie** de `pilot.db` alignee sur ce role. Jeu inchange de 100 segments
      apparies (wpilot 60 + wwitness 40 ;
      dev 39 / test 61), labels `anthropic/claude-sonnet-5.5` existants, sans
      re-annotation. **Decision operateur** : les labels du proxy sonnet-5.5
      font foi comme reference humaine ; annotateur unique, donc **aucun kappa
      inter-annotateurs n'est calcule ni rapporte**. 20 fenetres re-jugees :
      32 appels juge (31 ok, 1 troncature divisee), 20 paires QA ; latence juge
      mediane 3,9 s, p95 10,4 s, max 64,4 s (troncature) ; cout juge 0,0457 $
      + analyste 0,1888 $ = 0,2345 $ (< 5 $). Barre majeure
      (`calibrate --bar major --pair zh-fr`) : kappa dev **-0,066**
      (exactitude 0,872), kappa test **0,138** (exactitude 0,754) ; barre E.6
      informative : kappa test **0,076** (exactitude 0,443), ECE **0,715**
      (seuil 0,10, non calibre). **Garde de capacite : PAS eligible**
      (kappa test 0,138 < 0,30) ; verdicts sous controle humain. Artefacts
      regeneres dans `artifacts/annotations/` et
      `artifacts/annotations/major/` ; aucun seuil n'est applique.
- [x] **D-J20 requalification juge gemini (02/12/2026, plan 4.5)** : la
      requalification est faite avec `google/gemini-3.1-pro-preview` (backend
      `bk_8257aa914bdc`, thinking on, `json_schema`, `max_token:32768`, spec
      effective `bk_8257aa914bdc:google/gemini-3.1-pro-preview|thinking:on|max_token:32768|output:json_schema`)
      apres autorisation operateur (premiere tentative : HTTP 404, politique
      ZDR du compte excluant les endpoints Google). Meme protocole que D-J19 : copie de
      `pilot.db`, jeu inchange de 100 segments apparies (dev 39 / test 61),
      labels `anthropic/claude-sonnet-5.5` fixes, sans re-annotation, 1 passe
      par lot. 20 fenetres re-jugees (wpilot ch. 1-6, 9-18, 20 ; wwitness
      ch. 1-3) : 42 appels juge gemini (40 ok, 2 erreurs retentees), 20 paires
      QA ; latence juge mediane 87,6 s, p95 132,7 s, max 152,0 s ; cout juge
      5,4827 $ + analyste (scene) 0,2539 $ = 5,7367 $ (< 8 $). Barre majeure :
      kappa dev **-0,040** (exactitude 0,897), kappa test **0,041** (exactitude
      0,787). Barre E.6 : kappa dev 0,078 (exactitude 0,359), kappa test
      **0,087** (exactitude 0,443), ECE **0,847**. **Garde de capacite : PAS
      eligible** (kappa test 0,041 < 0,30 et ECE 0,847 > 0,10). Gemini ne
      depasse pas deepseek (barre majeure 0,041 vs 0,138 ; ECE 0,847 vs 0,715).
      **Conclusion : aucun juge teste ne passe la garde ; le controle humain
      reste obligatoire.** Juge configure et seuils inchanges ; aucun seuil
      n'est applique.
- [x] **D-J21 requalification juge gpt-6.1-sol (02/12/2026, plan 4.5)** : la
      requalification est faite avec `openai/gpt-6.1-sol` (backend
      `bk_8257aa914bdc`, thinking on, `json_schema`, `max_token:32768`, spec
      effective `bk_8257aa914bdc:openai/gpt-6.1-sol|thinking:on|max_token:32768|output:json_schema`) ;
      le ladder low/medium/high/xhigh/max est publie mais aucun effort explicite
      n'est envoye. Meme protocole que D-J19/D-J20 : copie de `pilot.db`, jeu
      inchange de 100 segments apparies (dev 39 / test 61), labels
      `anthropic/claude-sonnet-5.5` fixes, sans re-annotation, 1 passe par lot.
      20 fenetres re-jugees (wpilot ch. 1-6, 9-18, 20 ; wwitness ch. 1-3) : 38
      appels juge gpt, tous ok, 20 paires QA ; analyses de scene rejouees du
      cache gemini (0 appel analyste) ; latence juge mediane 26,6 s, p95 54,7 s,
      max 68,8 s ; cout juge **1,3551 $** (< 8 $). Barre majeure : kappa dev
      **-0,040** (exactitude 0,897), kappa test **-0,011** (exactitude 0,754).
      Barre E.6 : kappa dev 0,198 (exactitude 0,590), kappa test **0,061**
      (exactitude 0,475), ECE **0,693**. **Garde de capacite : PAS eligible**
      (kappa test -0,011 < 0,30 et ECE 0,693 > 0,10). **Signal diagnostique** :
      les 20 fenetres sont toutes `repair` au niveau fenetre (gemini 20/20,
      deepseek 19/20) alors que la barre majeure par segment donne -0,011 /
      0,041 / 0,138 ; **hypothese** : l'ecart vient au moins en partie du mapping
      severite/localisation par segment, pas seulement de la capacite du modele,
      a confirmer par l'unite de diagnostic meme-modele en cours. **Panel clos** :
      aucun des trois juges enregistres ne passe ; deepseek reste le plus proche
      sur la barre majeure (0,138), gpt a la meilleure calibration (ECE 0,693)
      mais le pire kappa majeur test. **Recommandation** : conserver le juge
      configure `deepseek/deepseek-v4.1-flash-1017`, ne modifier aucun seuil,
      verdicts consultatifs et controle humain obligatoire. Juge configure et
      seuils inchanges ; aucun seuil n'est applique.
- [x] **D-J23 diagnostic juge = traducteur (02/12/2026, plan 4.5, non-production)** :
      role `judge` pose sur `z-ai/glm-5.3-flash` (spec effective
      `bk_8257aa914bdc:z-ai/glm-5.3-flash|thinking:on|max_token:32768|output:json_schema`)
      dans une **copie** de `pilot.db` uniquement ; violation volontaire de D-M9,
      diagnostic et non proposition de production, base principale non touchee.
      Meme protocole et memes 20 fenetres/100 segments/labels fixes. 42 appels (40
      ok, 2 troncatures retentees), cout **0,0914 $**, latence mediane 30,4 s / p95
      262,8 s. Barre majeure kappa dev **-0,040** (exactitude 0,897), kappa test
      **-0,059** (exactitude 0,787) ; E.6 kappa dev 0,091 / test 0,076, ECE 0,746 ;
      garde **PAS eligible**. Matrice test : prevalence `repair` 11/61 = 18,0 %,
      TP 0 / FN 11 / FP 2 / TN 48, sensibilite **0,0**, specificite 0,96,
      acceptation **96,7 %**. Aucun des 14 segments `repair` du jeu ne recoit de
      defaut majeur glm (11 sans issue, 3 mineurs) ; les 15 majeurs glm des 20
      fenetres sont tous localises hors echantillon annote, et issues brutes et
      fusionnees concordent. **Cause : classe rare + juge laxiste (accord
      majoritaire), pas un defaut de mapping** (pe ~ 0,80, po 0,787 -> kappa
      ~ -0,06 malgre 79 % d'exactitude). Seul ecart mesure : les controles
      deterministes bloquants entrent dans la barre majeure machine (3 segments
      `repair` par `numbers`, tous `accepted` proxy), sans expliquer le rappel
      nul ; aucun code change. Comparaison : deepseek 0,138, gemini 0,041,
      gpt-6.1-sol -0,011 (D-J21 fusionne litellm), glm meme modele -0,059 ;
      hy4-flash arrete par decision operateur, sans chiffres.
- [x] **Audit externe des metriques juge (03/12/2026, `eval-judge-audit-recompute`,
      non-production, sans LLM)** : audit independant en lecture seule des lignes
      brutes du panel `openai/gpt-6.1-sol` (39 segments dev / 61 test, labels proxy
      sonnet-5.5 fixes) avec implementation propre (kappa/exactitude/confusion/ECE/
      fiabilite/prevalence/sensibilite/specificite/localisation/saturation) et IC
      bootstrap deterministes (2000 replicats, graine 20261203). **Arithmetique
      reproductible : oui**, 9/9 valeurs reportees a l'arrondi pres (major test
      kappa -0,01105, E.6 test kappa 0,060635), 0 discrepance arithmetique. **Pas
      un bug de code/mapping** : sous-declaration/sous-localisation (8 segments a
      issues / 61 en test) et prevalence extreme (`repair` 11/61, `accepted` E.6
      5/61) ; major test TP 1 / FP 5 / FN 10 / TN 45, sensibilite 0,091,
      specificite 0,900 ; E.6 test sensibilite 0,000. **Donnees/labels : SUSPECT,
      aucun BUG** (prevalence, ECE 3 tranches vides / 88,5 % haut, ECE dev 0,693333
      vs test 0,719098, archive deepseek/gemini absente, `poem` seulement en dev).
      **Injection deterministe sans LLM** : 16 cas, TP 8 / FP 0 / FN 0 / TN 8,
      sensibilite et specificite 1,000 (appareil deterministe seulement). Aucun
      seuil, prompt, modele, role, code applicatif ni donnee de production modifie ;
      **J9/R1 non cloture**, adjudication humaine toujours requise.
- [x] **Second rater a l'aveugle, Kimi K3.1 Pro (03/12/2026,
      `eval/judge-second-rater-kimi`, non-production)** : exception d'audit propre
      (`CLEAN AUDIT EXCEPTION`) sur chemin jetable, base copiee en lecture seule,
      aucune inscription du modele en base de production, aucun appel ecrit dans
      `llm_calls` de production. Modele `moonshotai/kimi-k3.1-pro` (MoonshotAI),
      famille independante du juge `deepseek/deepseek-v4.1-flash-1017` et du proxy
      `anthropic/claude-sonnet-5.5` ; thinking on, `max_token` 32768,
      `output:json_schema`, graine 20261203. Protocole **pre-enregistre et gele
      avant tout appel** (echantillon stratifie deterministe, IDs opaques, grille
      MQM v5 identique) : **N = 60** tire d'une population de reference de 100
      segments (39 dev / 61 test ; 94 eligibles apres exclusion de 6 `system`),
      echantillon 25 dev / 35 test, **20 appels**, 20 ok / 0 erreur, cout
      **0,54948057 USD** (projete 5,8303229, plafond 20, jamais depasse). Accords barre majeure : juge vs
      Kimi operationnel exactitude 0,933 [0,867, 0,983], kappa 0,565
      [-0,023, 0,880], sensibilite 0,750, specificite 0,946 ; semantique kappa
      0,302 [-0,053, 0,792] ; Kimi vs proxy exactitude 0,750, kappa 0,017
      [-0,143, 0,250], sensibilite 0,077 ; juge operationnel vs proxy kappa 0,017.
      Barre E.6 : juge vs Kimi exactitude 3 classes 0,533, exactitude reparation
      0,900, kappa 0,032. Localisation exacte F1 0,154, floue F1 0,308 (seule
      paire mesurable). **Discontinuites** : juge et Kimi concordent sur 56/60
      decisions majeures, chacun n'est d'accord avec le proxy que sur 45/60 ;
      saturation non explicative (toutes fenetres 5 repair / 10 flagged / 5
      accepted) ; capacite brute insuffisante (Kimi sous-appelle aussi les positifs
      proxy). Lecture : **label proxy unique en outlier**, plus une composante de
      mapping severite/localisation ; pas de saturation, pas de pure capacite. Detail :
      `.kilo/reports/eval-judge-second-rater-kimi.md` (`.kilo` local, hors git).
      Aucun seuil, prompt, modele, role, code applicatif ni donnee de production
      modifie ; **adjudication humaine obligatoire et toujours ouverte ; J9/R1
      non cloture**.
- [x] **Reference Opus 5.5 pour la calibration juge (04/12/2026,
      `eval-judge-opus-reference`, non-production, sans LLM)** : decision
      operateur **D-J24** — `anthropic/claude-opus-5.5` devient la reference
      humaine designee pour la calibration/adjudication du juge ; les autres
      usages du proxy sonnet-5.5 (D-P2, D-J4) restent inchanges. Recalcul a
      partir des artefacts geles (60 reponses Opus aveugles, bras juge 1/3/10,
      Kimi, proxy), **aucun nouvel appel LLM**. Juge configure vs Opus : kappa
      majeur **0,302** [-0,050, 0,792], exactitude 0,933, sensibilite 0,500,
      specificite 0,948 (TP 1 / FN 1 / FP 3 / TN 55). Bras 1/3/10 : kappa
      majeur operationnel **0,366 / 0,294 / 0,222** (semantique 0,474 / 0,366 /
      0,266) ; Kimi **0,302**. Trois classes : juge 0,107, bras 0,066 / 0,035 /
      0,015, Kimi 0,030. Localisation exacte F1 : juge 0,286, bras 0,321 /
      0,286 / 0,327, Kimi 0,327 ; severite QWK : juge 0,308, bras 0,335 /
      0,262 / 0,195, Kimi 0,255. **Garde de capacite : PAS eligible** pour tous
      (ECE acceptance juge 0,281 [0,163, 0,399], bras 0,251 / 0,229 / 0,244,
      Kimi 0,405 ; tous > 0,10). Le kappa global du juge est fragilise par
      l'echantillon : les 2 seuls repairs Opus sont en test (35 cas), le pli dev
      (25 cas) n'a aucun positif Opus ; kappa test du juge 0,278, ECE test 0,343.
      **J9/R1 restent ouverts** ; aucun seuil, prompt, modele, code, pipeline ou
      base modifie ; controle humain toujours obligatoire. Detail :
      `.kilo/reports/eval-judge-opus-reference.md` (local, hors git) ; artefacts
      `artifacts/audit/2026-12-04-opus-reference/` ; script
      `scripts/audit/opus_reference_metrics.py` ; tests
      `tests/unit/test_opus_reference_metrics.py`.
- [x] **Amendement D-J24 (extension a N = 100, 04/12/2026)** : le recalcul
      initial sur 60 cas donnait juge kappa majeur 0,302 / ECE 0,281 ; l'or Opus
      etendu a 100 cas donne juge kappa **0,115** [IC -0,078, 0,424] / ECE
      **0,319** [IC 0,228, 0,419], proxy kappa **-0,080**, **5 repairs Opus**
      dont le juge en attrape **1** et le proxy **0**. Le 0,302 sur 60 cas etait
      fragile (2 positifs seulement) et est **supersede par N = 100** pour le
      juge et le proxy ; les bras 1/3/10 et Kimi restent sur le recouvrement a
      60 cas, faute de labels tenus a l'ecart pour eux. Test seul : juge kappa
      0,168 / ECE 0,375 ; eligibles seuls N = 94 : kappa 0,155 / ECE 0,310.
      **Garde de capacite : PAS eligible aux deux titres** a N = 100 (kappa et
      ECE). J9/R1 restent ouverts ; aucun seuil, prompt, modele, code, pipeline
      ni base modifie.
- [x] **Alignement de prompt du juge (04/12/2026, D-J25, non-production)** :
      aligner la requete du juge sur celle du traducteur (typographie
      avant/apres post-traitement, scene complete, desambiguisation des
      severites critical/major, NOYAU DE LA BIBLE) **n'ameliore pas** l'accord
      avec Opus sur l'echantillon de 60 cas. aligned-1 kappa **0,414** contre
      baseline **0,474** (delta -0,060, IC -0,402..0,237) ; aligned-3 **-0,023**
      contre **0,366** (delta -0,389, IC -0,771..0,000) ; ECE **0,234 / 0,277**,
      toujours > 0,10 ; le kappa a trois classes et le QWK de severite baissent ;
      la garde de capacite echoue pour tous. **Aucun prompt ni seuil de
      production modifie.** Consequence : l'alignement de prompt n'est pas le
      correctif ; prochaines mesures = enrichissement en classe positive et/ou
      refonte de la grille du juge, sinon juge accepte comme **avis consultatif
      seulement**. J9/R1 restent ouverts.
- [x] **Positifs de production du juge (04/12/2026, D-J26, non-production)** :
      audit cas-temoin aveugle Opus 5.5 des positifs du juge sur un instantane
      de production. Le snapshot portait **17 lignes QA juge / 16 segments
      flagges distincts**, dont **7 severes (6 major + 1 critical) et 9
      mineurs**, et non 15 severes. Audit **N = 32** (16 flagges + 16
      controles, 8 appels, 0 erreur, **0,413704 USD** < plafond 20) : positifs
      severes **7/7 reels a mineur ou pire**, **4/7 confirmes major/critical**
      (PPV **57,1 %**, Wilson **25,0-84,2 %**), **3/7 reels mais degrades en
      mineur**, **0 fabrique** ; positifs mineurs **6/9 reels, 3/9 fausses
      alertes** ; controles **1/16 faux negatif major/critical** (C024, "de la
      Federation" ajoute ; meme entite que C008 flaggee) et **6/16 mineur ou
      pire**, **10/16 propres**. Accord cas-temoin binaire kappa **0,518**,
      trois classes **0,367**, severite **0,285** ; categorie exacte **10/16**.
      Aucune claim de prevalence (echantillon 1:1). **Conclusion** : positifs
      severes reels mais severite gonflee ; reparer chaque major du juge
      sur-reparerait **3/7** severes, accepter sur l'acceptation du juge
      manquerait **1 major + 5 mineurs** sur 16 controles ; le juge est un
      **triage utile, pas une porte autonome**. **Decision** : juge **avis
      consultatif seulement**, aucun seuil/prompt/modele/passe modifie ;
      hypotheses modele/passes/prompt/meme-modele **closes negatives**. Tout
      travail futur = refonte de grille avec jeu positif enrichi, ou
      acceptation de l'avis consultatif, jamais un nouvel echange. J9/R1
      restent ouverts. Script `scripts/audit/production_positives.py` ; tests
      `tests/unit/test_production_positives.py`.
- [x] **Juge en avis consultatif comme etat de production cible (04/12/2026,
      D-J27, docs-only)** : decision operateur : le juge reste **avis
      consultatif seulement** dans l'etat de production cible. **Aucune porte
      autonome** : pas de blocage, pas de reparation automatique et pas
      d'acceptation automatique sur la base du verdict du juge ; la relecture
      humaine/Opus et les controles deterministes bloquants restent
      **autoritaires**. **Aucun changement** de seuil (`kappa >= 0,30`,
      `ECE <= 0,10`), de modele (le role `judge` reste
      `deepseek/deepseek-v4.1-flash-1017`), de prompt ni de nombre de passes
      (defaut 3 / renforce 10) tant qu'un remplacement mesure n'est pas
      approuve. **Rationale** : D-J24 (reference Opus 5.5 ; juge kappa 0,115 /
      ECE 0,319 a N = 100, PAS eligible), D-J25 (alignement de prompt negatif),
      D-J26 (le nombre de passes n'explique pas le kappa ; positifs de
      production reels mais severite gonflee, 4/7 confirmes major/critical,
      3/7 sur-repares par une reparation automatique, 1/16 faux negatif
      major/critical dans les controles et 5 mineurs manques par une
      acceptation automatique). **Tout changement futur du juge** doit etre une
      **rubrique experimentale** avec un jeu de calibration enrichi
      **pre-enregistre**, un split **test/challenge**, la **garde de capacite**
      et une **approbation explicite de l'operateur** avant production ;
      l'experience **v7 est ouverte** et n'est **pas** une decision de
      production. **Statut** : J9/R1 restent ouverts, aucune cloture ; toutes
      les decisions et notes anterieures restent intactes. Aucun seuil, prompt,
      modele, code, pipeline ni base modifie par cette decision.
- [x] **Rubrique experimentale v7 : negative pour l'eligibilite, positive pour
      la severite (04/12/2026, D-J28, docs-only)** : rubrique v7 (severite
      stricte mutuellement exclusive, arbre de categories, une issue par
      segment, preuve + localisation, regle de typographie, NOYAU, regle de
      confiance) testee sur **100 cas panel** (39 dev / 61 test) + **32 cas de
      production en cas-temoin** (16 controles / 9 mineurs / 7 severes), en
      **1 et 3 passes**, **224 appels**, **0,916777 USD** < plafond 25, **2
      erreurs de passe sur une fenetre**. Kappa barre majeure : panel v5
      **0,115** -> v7 **0,469** ; test **0,168** -> **0,570** ; challenge v5
      **0,518** -> v7-1 **0,619**. Inflation de severite corrigee : precision
      majeure challenge **0,571** -> **1,000**, **C008/C011/C029** degrades en
      mineur par Opus, **aucun faux positif** sur la barre majeure du
      challenge. Cout en rappel : **3/6 repairs Opus manques**, QWK plus bas,
      localisation exacte non amelioree. **Garde de capacite en echec
      partout** : ECE acceptance **0,26-0,36** (panel 0,317 / 0,260 ; test
      0,358 / 0,292 ; held-out 0,351 / 0,304 ; challenge 0,345 / 0,362),
      loin de 0,10 ; 3 passes ne corrigent pas l'ECE et degradent le kappa
      challenge (**0,452** contre **0,619**) ; **1 passe** est le meilleur bras.
      **Verdict** : v7 **close negative experimentale pour l'eligibilite**
      (echec ECE), **positive pour le design de severite** ; **pas de
      promotion** en production, le juge reste `deepseek`, avis consultatif
      seulement, seuils et passes inchanges (D-J27). Prochaines options :
      correction de la calibration de confiance (ECE) ou acceptation definitive
      de l'avis consultatif ; aucun changement de production sans calibration
      pre-enregistree passant les deux jambes (kappa et ECE) et approbation
      explicite de l'operateur. J9/R1 restent ouverts ; D-J19 a D-J27 et les
      notes de calibration restent intactes. Aucun seuil, prompt, modele, code,
      pipeline, base, UI, migration ni deploiement modifie. Artefacts : commit
      `9ea7297` (`eval-judge-rubric-v7`, artefacts hors depot).
- [x] **Calibration de confiance v2 : negative, juge en avis consultatif
      (04/12/2026, D-J29, docs-only)** : jeu d'ajustement enrichi de **626 cas**
      (**39 panel dev** + **587 production labels Opus**, 20 positifs au total,
      18 enrichis) ; **test 61** et **challenge 32** inchanges, disjoints, sans
      recouvrement. **Verdict combine FAIL** : ECE test/challenge **0,2565 /
      0,2546** pour le bras primaire **v7-1** et **0,2331 / 0,2605** pour
      **v7-3** ; kappa inchange et bon (v7-1 **0,570 / 0,619**). L'enrichissement
      en positifs ne supprime pas le decalage de prevalence ; la confiance brute
      porte peu de signal (AUC **0,604 / 0,619**) et tous les bins de fiabilite
      peuples restent surestimes. **Seul map numeriquement passant** : une
      constante sans competence au taux de base (test **0,0798** / challenge
      **0,0998**), qui n'est pas une calibration de P(accept | confidence),
      explicitement **non eligible**, rapportee seulement comme diagnostic de
      plancher de prevalence. **Aucun artefact de production eligible** ;
      `judge_calibration_v7.json` est un enregistrement de reproductibilite
      (`production_eligible = false`). **Decision** : juge de production en
      **avis consultatif seulement** ; aucun prompt v7, aucun map, aucun
      changement de seuil ou de passe, aucune integration. La voie post-hoc est
      **close negative** ; tout travail futur doit refondre la sortie de
      confiance ou accepter l'avis consultatif, avec nouvelle calibration
      pre-enregistree et approbation explicite de l'operateur. J9/R1 restent
      ouverts ; D-J19 a D-J28, XLSum/Gutenberg et les notes de calibration
      restent intacts. Aucun seuil, prompt, modele, code, pipeline, base, UI,
      migration, artefact ni deploiement modifie. Artefacts : commits `e50a515` /
      `c470b09` (`eval/judge-confidence-calibration-v2`, hors depot) ; rapport
      `.kilo/reports/eval-judge-confidence-calibration-v2.md`.
- [x] **Juge consultatif applique au routage (04/12/2026, D-J30, code + tests)** :
      `qa/routing.route` ne renvoie plus `repair` sur un defaut `critical`/`major`
      du juge : ces defauts produisent `flagged` (score conserve). Seuls les
      controles deterministes bloquants reparent ; un echec `warning` signale
      sans reparer. `qa/routing.repair_targets` ignore les issues du juge : seuls
      les suspects des controles deterministes en echec ciblent des segments ;
      sans cible deterministe, liste vide et publication `flagged` (invariant 5).
      Le comparateur `evaluation/judge_audit.operational_decision` suit la meme
      regle. Inchange : seuils, score, statuts par segment, prompts, modele,
      passes, seconde chance (mecanisme differe distinct, non modifie). D-J27
      reste en vigueur ; J9/R1 restent ouverts. Tests : `test_routing.py`,
      `test_repair_targets.py`, `test_translation_pipeline.py`,
      `test_audit_judge_metrics.py`.
- [x] **Diagnostic J2-bis (30/10, « Diagnostiquer juge + contrôles »)** :

      `probes.propose_ratio_bounds` (nouvelle sonde) — bornes zh→fr re-calibrées
      (55,4 % de FP sur 1133 traductions publiées → 0,7 % ; dialogue (0.9, 6.2),
      narration (1.58, 6.53), `poem`/`system` inchangés n<30) ;
      `probes.probe_names` (nouvelle sonde) — FP **57 %** wpilot / 13 % wwitness,
      rappel 99/89 % → **`names` regradué `warning`** (doctrine §2.2) ;
      `probes.probe_judge_severity` (nouvelle sonde) — juge précis (1,0) mais
      **rappel 0,15** sur les 89 refus humains (barre = `judge.md`/modèle,
      E.17.4 ter) ; effet mesuré : **κ test 0,127 → 0,203** (exactitude 0,69),
      garde 0,35 toujours refusée par le rappel du juge — `test_probes.py`

### J3 — Robustesse source et sortie *(promus)*

- [x] **E-5b** paratexte de traducteur/éditeur — **livré le 04/11** : règle de profil
      (`CleanerRules.credit` sur `en`/`fr`, ancrée en début de ligne, ligne ≤ 160 car., vue de
      matching insensible au balisage inline et aux NBSP — variante `<b>Translator: </b>` du ch. 3
      couverte ; jamais de mot-clé d'une langue dans `other`) + repli structurel agnostique du
      script (`detect_repeated_headers`/`strip_repeated_headers` : même ligne courte répétée en
      tête (3 premières lignes non vides) de ≥ 80 % des chapitres **et** ≥ 2 chapitres,
      `Settings.paratext_repeat_ratio=0.80` ; retrait à l'en-tête seul) ; rien supprimé sans trace
      (`RemovedLine(text, cause)` → `chapter_author_notes`, migration `0023` **provisoire** —
      numéro attribué à la fusion, plan §8) ; rapport d'ingestion enrichi (« paratexte retiré :
      N ligne(s) (rule/repeated-header) — relecture humaine » + échantillons, `paratext` dans
      `IngestionReportOut`) ; constat mesuré 20/20 chapitres sur `example/` ; tests extraits
      minimaux versionnés (« The translator nodded. » conservé ; 20/20 détecté, 2/20 non ;
      idempotence de `clean` ; `other` sans mot-clé) + persistance round-trip/purge. **Ops
      pilote 04/11** : wpilot-en re-ingéré (1052→1032 segments, trace `rule: 20`, traductions
      invalidées comme prévu) ; wpilot re-exporté (990 segments) → wpilot-fr re-ingéré (source =
      traduction glm, plus l'ancienne ; traductions invalidées) — sauvegardes
      `archive/pilot-j3-20261104.db` + `archive/wpilot-export-pre-j3-20261104.epub` ; jeux
      annotés κ **préservés** (wpilot/wwitness non touchés). Reliquat : entités de crédits
      (« Strivon, Ash », « Geoffrey_ », « Lancent ») en bible v6 de wpilot-en — inertes (plus
      d'occurrence source), prunées au prochain pré-passe (`prepass.reduce`) ; limites connues
      documentées dans la sonde (litanie de tête ≥ 80 % retirée — revue humaine ; « Traduit par
      … » initial court retiré — pas de restriction de région)
- [x] **V-14** sonde de détection des crédits (H12) — **faite le 04/11** avec E-5b : sonde
      `probe_credits` (banc FP/FN sur le pipeline réel `clean` + `detect_repeated_headers` +
      `strip_repeated_headers`, témoin épinglé « The translator nodded. ») ; verdict `ok`,
      **précision = rappel = 1.0** (banc extraits minimaux versionnés + corpus réel `example/`
      20/20) — §6.1 rang 12
- [x] **E-5** notes d'auteur — **livré le 04/11 (J3)** : la persistance
      (`chapter_author_notes`, cause) vient d'E-5b. Webui : panneau de l'écran Relecture
      (affichage + édition du texte, cause immuable, suppression = décision humaine
      confirmée et tracée — `GET/PATCH/DELETE /author-notes`, `AuthorNoteOut`). Export :
      option « section Notes » (`build_epub(notes=…)`, annexe **non traduite** — notes
      verbatim dans la langue source, chapitre + cause, absente si aucune note ; option
      webui + CLI `--notes` + `notes` dans la clé d'étape export). Règles `author_note`
      élargies par profil source (`_EN_AUTHOR_NOTE_RE`/`_FR_AUTHOR_NOTE_RE` : marqueurs
      auteur/éditeur/traducteur ancrés en début de ligne, terminés par deux-points ou fin de
      ligne — jamais « The author's note was harsh. » ; bloc jusqu'à la ligne vide ; trace du
      marqueur seul, jamais de note vide ; `other` sans mot-clé). Tests extraits minimaux,
      export, web.
- [x] **F-7** fenêtrage adaptatif de la traduction — **livré le 04/11 (J3)** :
      découpage a priori (`translator.plan_translation_windows`, modèle
      `plan_judge_batches` : sortie estimée ×1,5 + enveloppe 64 tokens/segment, budget =
      plafond rôle ∧ modèle × 0,8, `TRANSLATE_WINDOWING_VERSION`, déterministe — segment
      seul surdimensionné gardé seul) ; **repli par division** sur `LlmTruncatedError`
      (`_translate_divided` : fenêtre coupée en deux, chaque moitié avec sa propre clé
      `translation_division_key` — composition ordonnée des IDs ; unité indivisible =
      re-levée explicite) ; chevauchement de continuité intra-chapitre
      (`context.continuity.window_tail` : règle **uniforme** partagée avec le replay — les
      segments traduits qui précèdent la fenêtre, sinon la queue du chapitre précédent) ;
      `context_hash` par sous-fenêtre (`_translate_chapter` orchestre, `_translate_window_unit`
      = pipeline complet par fenêtre : scène, QA, juge, réparation, persistance) ; difficulté
      C2.2 = chapitre entier (même spec pour toutes les sous-fenêtres) ; invalidation par
      **replay de groupes de hash** (`audit.rebuild_window_context` : chaque groupe de
      `context_hash` est rejoué comme fenêtre, forme « groupe » ou « chapitre entier » pour
      les lignes de re-traduction ciblée) ; `rejudge_windows` par groupe de hash (ancrage QA
      par fenêtre, BF-10) ; `retranslate_segments` publie sous le hash de sa fenêtre (jamais
      de mélange qui rendrait le chapitre périmé). Un chapitre long ne échoue plus
      entièrement. Tests : planning, division, continuité, replay, intégration (10 segments →
      sous-fenêtres, reprise zéro appel).

### J4 — Lot E : typographie par profil, titres, profils, export

- [x] **E-1/E-2 (`fr`)** `TypographyProfile` (`fr` corrigé, `none` identité déclarée),
      `apply_typography` via `get_profile`, normalisation puis insertion des espaces
      `: ; ! ? »` — `test_typography_properties.py`, `test_typography.py`
- [x] **E-1/E-2 reste** : profils `en`, `es`, `de`, `it`, `ru`, `ja`, `zh`/`ko` (+`pt`) au
      registre de typographie — paire de guillemets + espacement internes par profil,
      casse de titre `sentence`, `dialogue_style` `dash` (es/ru : tiret de dialogue converti
      par le post-traitement, `dash_spacing` spaced/glued), `1,234` conservé hors `fr`,
      ordinaux `fr` seul. Guillemets droits collés au CJK : rôle par profondeur.
      `test_typography.py` + propriétés dérivées du registre (`test_typography_properties.py`)
- [x] **E-4** titres traduits : segment `title` (index `p00000`, invariant 1 — les segments
      existants gardent leurs IDs), créé à la ré-ingestion (`attach_title_segment`) ou par
      `factory titles <work_id>` ; traduit, jugé, haché comme les autres (`TRANSLATED_TYPES`
      étendu) ; rendu en `h1` (jamais en paragraphe). Libellés par profil cible
      (`chapter_label` gabarit `{n}`, repli générique `#N` ; glossaire/notes/description DC).
      Étape « métadonnées » (titre/auteur d'œuvre, rôle `translator`, prompt en code
      `METADATA_PROMPT_VERSION`, table `work_metadata` append-only) — branchée sur le stage
      `translate` et l'activité `work_metadata_activity` du workflow durable ; export hors
      LLM (repli source). Migration 0024
- [x] **E-6** profils `ko`, `ru`, `de`, `es`, `it`, `pt` déclaratifs : chapitrage (latins
      partagés `_LATIN_CHAPTER_RES`, `Глава`, `제N장`), T-V (`PolitenessRules.forms` pour les
      prompts), flexions (`TermRules.inflections`), `dialog_quotes`, `script`, ratios par
      famille provisoires (à calibrer V-7), `number_separators` par famille ; jeu minimal de
      tests par profil (`test_languages.py`) ; `other` = repli visible (`fallback_language_codes`
      ne rapporte plus que les langues hors registre)
- [x] **E-7** TOC hiérarchique arc → chapitre (sections nommées, repli `#N`, cas unique non
      nommé à plat) ; JSONL complet : `context_hash`, `model`, `status`, `author`
      (`human`/`machine`, auteur de la décision) — `test_m5.py`
- [x] Indicateur « produit par une version antérieure du prompt » (plan §2.3) :
      `translations.prompt_fingerprint` (migration 0024, nullable sans backfill),
      `prompt_outdated` calculé contre les empreintes effectives courantes
      (`production_prompt_fingerprints` : traduction + réparation, placeholders de langue
      remplacés) ; chip `warn` sur l'écran de relecture (API + webui)

### J5 — Pré-passe v2 (un seul schéma d'extraction) — **livré le 04/11**

- [x] **C-1/C-2** genre, honorifique, auto-désignation : extraction (`gender` + preuve,
      `disambiguator`, `alias_of`, `honorific`, `self_refs`, `statut`/`camp`), persistance
      versionnée (table `person_markers` append-only, `entities.gender` + `gender_from_chapter`),
      vote pondéré par les preuves (`reduce_gender` : évidence × 2, transition explicite l'emporte
      à date) ; prompts v5 paramétrés par les drapeaux de profil (`gendered_source`,
      `has_grammatical_gender`) — `test_person_markers.py`, `test_extract_prompt.py`
- [x] **D-2** index d'alias source-aware : frontières de mots par script (`AliasIndex(
      source_language=…)` = règle du profil source, repli par script de la forme) — « Han » ≠
      « Hannah », « Ma Ry » ≠ « Mary » ; `_compact` latin garde espaces/apostrophes
      (`languages.compact_form_key`) — `test_alias_index.py`, `test_reduce.py`
- [x] **D-3** fusions avec contexte (extraits `segment_id` + relations/faits dans `_alias_messages`
      et `_validate_type`), sans plafond silencieux : lots `AliasBatchResolution` à couverture
      totale, **reliquat** compté (`ResolvedEntities.reliquat`, bilan A-8) ; seuil de longueur par
      script (`TermRules.variant_min_len`) ; sonde `variant_cap` adaptée (reliquat structurel = 0)
      — `test_degradations.py`, `test_probes.py`, `test_reduce.py`
- [x] **D-4** homonymes (`disambiguator` + validation LLM `EntitySplit`), **lien daté
      `alias_of`/`alias_of_from_chapter`** (révélation d'identité, deux entités distinctes — pas de
      fusion ; H3 étendu) — `test_reduce.py`, `test_alias_anti_spoiler.py`
- [x] **D-5** fiches à date bornées (`FACT_CARD_LIMIT = 8`), fold périodique (`fold_facts` :
      condensé daté du plus grand chapitre replié, contradictions → survivant conservé),
      `supersedes_ids`, facettes `statut`/`camp` — `test_fact_fold.py`, `test_assembler.py`
- [x] **D-6** guide de style sur extraits source stratifiés (`source_excerpts`, `segment_id`),
      `idioms_fixed_expressions` + `address_and_names`, rendu neutre, lecture tolérante de
      `chengyu` — `test_style_guide.py`, `test_assembler.py`
- [x] Migration `0025` (nullable, sans backfill) + correctifs SQLite (`SQLITE_COLUMN_PATCHES`,
      dont le rejeu manquant de `0024.translations.prompt_fingerprint`) ; `CONTEXT_RENDER_VERSION`
      → 4 (campagne 1)

### J6 — Assemblage du contexte et rendu (campagne 1, `CONTEXT_RENDER_VERSION` → 5) — **livré le 05/11**

- [x] **C-3** rendu genre (`genre :` + pronoms attendus, régime à date — `gv`/`ao` dans
      `entity_refs`) + matrice d'appel dirigée avec niveau (P9, migration `0026`) ; **C-4**
      contrôle d'accord (`check_gender_agreement`, `warning`, banc contrastif **V-15** vert ;
      promotion `blocking` à arbitrer après mesure) ; **C-5** webui genre (`edit_gender`
      append-only + indicateur « N entités de genre inconnu ») ; **C-6** prompt
- [x] **D-1 reste** (consommation de `alias_of` : ligne d'identité à la révélation, `present`
      étendu à la cible) ; **D-7** résumés par la tête + état de fin d'arc dérivé (ref `arc_state`)
      + plafond proportionnel + repli `bound_summary` mesuré ; **D-8** noyau composite (rôle
      protagoniste, `entities.role`) et budget de préfixe à dégradation visible
- [x] **D-9** delta d'entités entre lots d'arcs (subsume C3.4) — **livré** : canaux locuteurs de
      la scène (`ChapterResult.delta_speakers`, surface attendue de F-2) + balayage d'extraction
      delta (`delta-extract.md` ↔ `DeltaExtraction`, un appel `extractor` par chapitre, idempotent),
      phase à chaque frontière de lot (`BookWorkflow`, « entre deux lots et en fin de run ») et en
      fin de run local (`prepass.delta.run_delta_phase`), append-only `auteur="delta"` en `version`
      1 (non décidée jusqu'au `namer`, survivant à la re-dérivation — `persist_entities`),
      daté par balayage du texte source (anti-spoiler exact), invalidation ciblée (`invalidate_stale`
      ne marque que les fenêtres contenant la forme) — sans migration

### J7 — Lot F : prompts, scène, réparation (campagne 2)

- [x] **F-1** prompt de traduction par blocs de profil — **livré le 05/11** : 12 blocs de règles
      par sujet dans le fragment partagé `translate-constraints.md` (R7/F2, traduction +
      réparation), renseignés par le profil cible (`translate_rule_blocks`) — dialogues dérivés
      du `TypographyProfile`, genre dérivé de `has_grammatical_gender`, sujets écrits portés par
      `TranslateRules` (défauts génériques + surcharge fr) ; couvert par `prompt_fingerprint`
      (sans migration ni montée de `CONTEXT_RENDER_VERSION`) — `tests/unit/test_translate_rules.py`
- [x] **F-2** lecture de la scène — **livré le 05/11 soir** : consigne contraignante dans le
      fragment partagé (`intent` preserve/adapt/gloss + politesse par locuteur, matrice
      d'appel prime) ; `Speaker.politeness` énuméré sur le vocabulaire de la matrice
      (`tu`/`vous`, `familier`/`neutre`/`respectueux`/`honorifique`, `unknown`) ;
      `speakers[].entity` non rattaché = forme de surface → candidats delta (D-9) ; couvert
      par `prompt_fingerprint` — `tests/unit/test_scene_reading.py`
- [x] **F-4** voix/temps à l'analyste — **livré le 05/11 soir** : extrait « VOIX ET TEMPS DU
      RÉCIT » (facettes `voice`/`tense` du guide) en tête du préfixe-scène, guide complet
      réservé au traducteur/juge (R12/F10 préservé) ; mention « Pas de guide de style »
      retirée de `scene.md` ; clé de scène = empreinte de contenu du bloc rendu (`vt`) ;
      `CONTEXT_RENDER_VERSION` 5 → 6 (F-8 montera cumulativement dans la même version)
- [x] **F-5** tentative guidée à contexte complet — **livré le 06/11** : analyse de scène dans le
      cadre de réparation (bloc de la passe de traduction), voisinage ±2 avec traduction
      courante, `goal="reformulate"` pour `retranslate_segments` (« autre formulation, même
      fidelite) ; `ATTEMPT_MESSAGE_VERSION` 3 + `goal` et empreinte du bloc scene rendu dans
      les cles ; **decision 02/12 (invariant 6)** : les traductions voisines rendues entrent dans
      la cle de tentative (`_neighbor_fingerprint`, IDs + hashes seulement, jamais le texte
      brut ; re-key assume des tentatives existantes) - `tests/unit/test_repair_frame.py`
- [x] **F-6** réparation locale — **livré le 06/11** : `qa/routing.repair_targets` — un défaut
      sans segment n'élargit plus la cible : attribution déterministe aux locus probables
      (segments à risque de la scène) ou dégradation en `warning` (aucune réparation,
      publication `flagged`) ; `_sc_targets`/B-3 inchangés (tension notée) —
      `tests/unit/test_repair_targets.py`
- [x] **F-8** continuité complète — **livré le 06/11** : clause 2 — au premier passage (rien de
      traduit avant la fenêtre), la section verbatim est omise entièrement (pas de source nu) ;
      le mélange reste étiqueté `(source non traduite)` (clause 1, J6) ; amorce d'arc D-7 (J6) ;
      `CONTEXT_RENDER_VERSION` reste à 6 (montées cumulatives) — `tests/unit/test_assembler.py`
- [x] **F-9** escalade proportionnelle + température par rôle (sonde
      `hard_window_rate` adaptée) — **livré le 06/11** :
      - [x] volet 1 — escalade **proportionnelle** : `hard_window_steps` (part de
            `poem`/`system` ≥ `HARD_WINDOW_SHARE` = 0,2 ; ≥ 0,5 → deux crans,
            sommet de l'échelle), note de risque = un cran ; sonde
            `hard_window_rate` alignée sur la règle de production
            (`below_share` compte le signal isolé supprimé) — `test_assembler.py`,
            `test_roles.py`, `test_probes.py`
      - [x] volet 2 — `scene.risk_segments` escalade la **passe initiale** par un
            second appel ciblé (namespace de clé `scene_risk`, `goal="reformulate"`,
            effort escaladé d'un cran) ; provenance des textes publiés portée par
            `repaired_rows` (modèle réel + clé de ligne) — `test_repair_frame.py`,
            `test_translation_pipeline.py`
      - [x] volet 3 — `SegmentRules` : le profil porte désormais **toute**
            l'heuristique de typage poésie (motif `poem_hint` + longueur
            `poem_max_chars`, 20 par défaut) ; plus de seuil de longueur en dur
            dans `segmenter.classify_segment` — `test_segmenter.py`
      - [x] volet 4 — température **par rôle** : `RoleConfig.temperature` +
            `llm_roles.temperature` (migration 0027, NULL = défaut du rôle),
            défauts `translator`/`second_chance_translator` = 0,2, spec (invariant 6),
            webui (champ + aperçu d'impact), garde des modèles raisonnants conservée
            — `test_config_store.py`, `test_llm_client.py`, `test_llm_config.py`
- [x] **F-10** politesse par profil cible — **livré le 06/11** : le bloc
      `__POLITENESS_RULES__` (traduction + réparation) rend « MATRICE D'APPEL »
      depuis les rôles/formes du profil **cible** (étiquette canonique rappelée
      seulement si la forme affichée en diffère) ; plus aucune paire de formes
      en dur dans `pipeline.py` ; profil sans distinction T-V → jeton retiré ;
      `CONTEXT_RENDER_VERSION` reste à 6 (rendu dans le prompt, couvert par
      `prompt_fingerprint`) — `test_prompt_formatting.py`, `test_repair_messages.py`
### J8 — Lot G : audit — **terminé** (G-1 → G-4 livrés le 06/11)

- [x] **G-1** boucle audit → correction → ré-audit bornée, persistée (`audit_findings`) ; ferme l'écart
      sur l'invariant 8 — **livré le 06/11** : `factory/audit/closed_loop.py` (`audit_max_rounds` = 2,
      arrêt si les écarts `blocking` ne baissent plus), invalidation **par segment**
      (`mark_segments_stale`, appelée par `retranslate_segments(invalidate=True)` avant publication,
      le groupe `F-7` garde son hash), gravité `blocking`/`warning` (G-4 : seuls les `blocking`
      rouvrent, `new_entity` reste rapporté), rondes persistées (migration `0028` : round, kind,
      severity, entity, segment, details, status `open|reported|repaired|remaining`), run
      `audit-{work_id}` agrégé au budget avec `translate-`/`seam-` (A-5) et au coût de la webui ;
      l'audit n'étant plus en lecture seule, `STAGE_CONFLICTS["audit"]` le verrouille comme
      `translate` — `test_m4.py`, `test_arc_audit.py`, `test_rename.py`
- [x] **G-2** dérive stylistique — **livré le 06/11** : `factory/audit/style.py` (métriques
      déterministes chapitre/arc — longueur de phrase, part de dialogue, ratio cible/source,
      richesse lexicale, ponctuation — z-score borné `style_drift_z` = 2,5, `style_drift_min_arcs`
      = 3 ; `AuditFinding(kind="style_drift")` warning sans `segment_id`) + étage LLM échantillonné
      (frontières d'arcs, rôle `analyst`, `prompts/v5/style_audit.md`, borné par
      `style_audit_max_pairs`/`_segments`/`_min_chars`, clé sur IDs/hashes + empreinte de prompt) ;
      l'étage LLM vit dans `run_audit_correction` (pas dans `audit_work`, qui reste une lecture) et
      se coupe par `style_audit_enabled=False`. Tests : `test_style_audit.py` (unitaire + intégration),
      `test_m4.py` (verdict LLM = warning persisté, aucune re-traduction)
- [x] **G-3** tu/vous et noms **à date** et **par segment** — **livré le 06/11** : `audit_work`
      construit par chapitre les mêmes filtres que l'assemblage (`_present_entities_at_date`,
      `_decision_by_entity`) et les passe aux contrôles ; `check_term_variants` ignore décisions
      futures et alias non révélés ; `check_new_entities` ne signale qu'à partir de la révélation et
      porte le `segment_id` (warning) ; `check_tu_vous` applique la matrice d'appel en vigueur au
      chapitre (`_address_rules_a_date`) et le prédicat de la QA (`_tu_vous_violates`) **par
      segment** — chaque écart devient un `blocking` avec `segment_id`, rouvrable par G-1.
      Tests : `test_arc_audit.py` (date, révélation, localisation), `test_m4.py` (boucle fermée :
      un `tu/vous` ciblé est re-traduit, la ronde passe `repaired`)
- [x] **G-4** seuls les écarts `blocking` rouvrent une traduction — **livré le 06/11** : gravité
      centralisée dans `audit/findings.py` (`FINDING_SEVERITY`), `new_entity`/`style_drift` =
      `warning`, **type inconnu = warning** (jamais de réécriture par défaut) ; `blocking_targets`
      ne retient que les `blocking` avec `segment_id`, un agrégat reste rapporté
      (`stop_reason="reported"`). Ajouter un futur type `blocking` exige une entrée dans la map et
      un test de sélection. Tests : `test_arc_audit.py` (type inconnu), `test_m4.py` (audit
      warning-only : `new_entity` `reported`, aucune re-traduction, `rounds=0`)
- [x] **Synchronisation webui post-J8** — **livré le 06/11** : l'écran Audit expose la gravité
      (`blocking`/`warning`, G-4), les rondes persistées (`GET /works/{id}/audit/history`,
      statuts `open|reported|repaired|remaining`, G-1) et le lancement du job d'audit ; le texte
      d'introduction et l'aide ne décrivent plus l'audit comme « lecture seule ». Les réglages
      récents sont exposés dans `SETTING_SCHEMAS` (`audit_max_rounds`, `style_*`,
      `second_chance_min_gain`, `naming_confidence_threshold`, `review_max_decisions`) ; le filtre
      de rôles de Provenance vient de `/llm/roles` ; le journal d'audit admin (`/audit-log`) est
      affiché. Tests : `test_review.py::test_audit_findings_expose_severity_and_persisted_rounds`,
      `test_config_store.py`, `test_llm_config.py`.

### J9 — SOTA avancé (décisions écrites, plan §5/J9)

- [x] Refine source-ancre, exemplaires de style, metriques litteraires, QE neuronale independante,
      multi-candidats - **decide le 02/12/2026** (plan section 5/J9) : QE -> J10/QE-1 ; exemplaires de
      style -> J11/ST-1 (sous ablation) ; refine, multi-candidats et metriques litteraires **rejetes**
      avec rationale et consequence
- [x] Serie hors MVP : audit de derive inter-ouvrages, contexte serie dans `extract`, vue groupee,
      export de glossaire marquant l'herite - **decide le 02/12/2026** : tous integres a **J12**
      (ordre S12.1 -> S12.2/S12.3 -> S12.4, plan section 5/J12)

### Ablations (plan §7)

- [ ] Ablation appariée par jalon (états : `bc03800` · HEAD pilote · J2 · J3 · J4 · J5+J6 · J7 par
      sous-étape · J8), effet minimal détectable annoncé avant chaque campagne
- [x] Etats d'ablation identifies par SHA (02/12/2026) : (0) `bc03800`, (1) pilote/J2 `5e47c5c`,
      J3 `691e6f7`, J4 `e874792`, J5 `e296ef6`, J6 `9460705`, J7 `ff03189`, J8 `7378347`, HEAD
      `a8c8875` ; date, preuve et reproductibilite dans le tableau "Etats compares" de
      `docs/plan.md` §7.
- [x] **Ablation deterministe non-juge (02/12/2026)** : extraction en lecture seule des bases
      archivees (`scripts/eval_ablation_campaign.py`, module `factory/evaluation/ablation.py`,
      artefact `artifacts/ablations/2026-12-02-deterministic-ablation.md` + `.json`). Etats
      mesures : pilote/J1 archive (proxy J2), J3, HEAD (`pilot.db`) -- tous `PARTIAL`, aucun
      manifeste de run ne porte le SHA documente. Etats `NOT AVAILABLE` : baseline-0 `bc03800`,
      J4-J8 (aucune base ni artefact dans `archive/`, a la racine ou dans les workspaces
      distants inspectes). Metriques : volumes, statuts finaux, ratios par langue source, 17
      controles deterministes, appels/cout/latence `llm_calls` avec cout du juge separe.
      Comparaisons appariees : pilote->J3 (1735 segments communs), J3->HEAD (1133).
- [ ] **Reste juge/depense de l'ablation** : score MQM humain et kappa humain/juge par etat,
      FP/FN par controle, QE neuronale et verdict de qualite, cout d'un etat non archive
      (necessiterait de nouveaux appels LLM). Bloque tant que le juge et un budget dedie ne sont
      pas disponibles.
- [ ] Seuils pré-enregistrés (plan §6.3) respectés ; toute révision passe par dev/test (§2.1)

## 5. Validation des hypothèses ◇ (`docs/plan.md` §6)

Classes : **P** propriété (CI) · **M** mesure sans LLM · **J** jugement (hors CI).

- [x] V-1 `hypothesis` (dev, épinglée) + profils `ci`/`explore`
- [x] V-2 propriétés de typographie par profil (H1) — inventaire dérivé du registre
- [x] V-3 exhaustivité du `context_hash` par mutation + inventaire pydantic (H4)
- [x] V-4 anti-spoiler des alias, propriété (H3) — *teste le filtre ; la sémantique de révélation est
      à étendre avec D-4*
- [x] V-5 `evaluation/probes.py` : `ProbeResult`, `variant_cap` (H2), `hard_window_rate` (H7),
      `typography_delta` (H10) ; `_git_commit` déplacé dans `factory/provenance.py`
- [x] V-6 banc construit `tu_vous` précision **et** rappel (H6)
- [x] V-7 sonde `ratio_calibration` (H5), prête à consommer un JSONL
- [x] V-11 `evaluation/parallel_corpus.py` (réutilise `parse_epub`, crédits configurables,
      appariement par chapitre) — `test_parallel_corpus.py`
- [x] V-12 aligneur paragraphe monotone : **adopte** 02/12 sur les donnees de V-11
      (`scripts/eval_v12_aligner.py`, `tests/unit/test_v12_aligner_eval.py`,
      `docs/decisions/2026-12-02-v12-aligner-decision.md`) : 990/990 segments source,
      1033/1033 cibles, 25,9 % de groupes non 1-1, ecart median de longueur 9,0 % vs 13,1 %,
      cout median 9,9 ms/chapitre ; cablage production hors perimetre
- [x] V-8a `JudgePass.issue_keys` — 27/10
- [x] **V-8** — 30/10 : `reliability_table`/`ece` + sonde `judge_agreement` + comparaison H14
      (verdicts sur jeu annote zh->fr, cf. J2) · **V-13** - 30/10 : banc FP/FN, verdict `ok`
      avec donnees (cf. J2) ; 02/12 : corpus latin->latin ferme, promotion en attente de
      mesure ; **V-14** - 04/11 : sonde `credits` (H12), verdict `ok`,
      précision = rappel = 1.0 (banc extraits minimaux versionnés + corpus réel `example/`
      20/20, témoin « The translator nodded. » conservé ; cf. J3) · [x] V-15 (J6, livré 05/11 :
      banc contrastif C-4)
- [x] V-9 sonde `judge_length_bias` (nom canonique) + transport stub biaise/neutre ;
      sous-commande `probe judge-length-bias` (`--stub`, `--threshold`, `--max-items`) -
      instrument livre le 02/12 ; **mesure LLM reelle (02/12, H8, n = 60 paires)** :
      sonde `alert` (p = 0,0048, r ajuste = -0,256, sens allongees notees plus bas),
      test apparie du protocole P(allongee > originale) = 13/60 = 0,217 (23/60 en sens
      inverse, 24 ex aequo, signe exact p = 0,132 ; t apparie exact p = 0,052, permutation
      p = 0,052) -> effet plausible mais non robuste au seuil 0,05, **biais non confirme,
      reste ouvert** ; juge substitue `deepseek/deepseek-v4.1-flash-1017` (`thinking:off`)
      car `qwen/qwen3.8-flash` inutilisable (600-850 s/appel, erreurs repetees), prompt v5,
      1 passe (production : 3) -> caveat ; echantillon effectif 39 wpilot / 21 wwitness
      (au lieu de 30/30) ; p de la sonde anti-conservateur en conception appariee
      (120 items issus de 60 paires, traites comme independants)
- [x] V-10a rapports `artifacts/probes/<work>/<date>.json` + CLI `probe` (dix sondes ; onze
      avec `judge-length-bias`, V-9 02/12) - 01/12 ; **garde de non-ecrasement (02/12)** :
      le writer refuse par defaut un rapport existant avec une erreur explicite nommant le
      chemin, `--force` le remplace, l'ecriture est atomique (fichier temporaire + `os.replace`)
      et le contrat de chemin reste inchange
- [x] V-10b onglet « Sondes » de l'écran Évaluation (`GET /api/works/{work_id}/probes`, tests) - 02/12
- [!] **Non automatisable en CI** (encadré, pas tranché) : H8, H9, H14 (corrélation humaine), H15 ;
      jeu annoté humain à constituer par l'opérateur — *30/10 : H9 et H14 ont reçu leur verdict
      machine sur le jeu annoté (étiquettes proxy D-P2) ; la corrélation à l'humain attend la
      relecture humaine du jeu (toujours souhaitable)*

## 6. Orchestration, reprise, parallélisme — terminé (16–22/10)

- [x] **M3 Durable** : `BookWorkflow`/`ArcWorkflow`/`ChapterWorkflow`, `continue-as-new`, activités
      idempotentes, retries, reprise après crash, budget sur signaux — 16/10
- [x] **M4** : `arc_concurrency`, continuité d'arc, couture, audit (`arc_audit`), invalidation — 16/10
- [x] `JobManager` (webui + CLI) : pause, arrêt dur, reprise sans perte, retry, crash recovery, verrou
- [x] Parallélisme des appels LLM : `fan_out`, `FACTORY_LLM_PHASE_CONCURRENCY`, stabilisation M4 — 20/10
- [x] Pipeline complet depuis la fiche œuvre (ingest → prepass → translate → audit → export, arrêt à
      la première erreur, jamais de reprise à zéro) — 22/10
- [x] « Arrêter et lancer » sur job actif (`stop_active`, conflits calculés par le serveur) — 22/10
- [x] Harmonisation de la reprise : plan partage `resume_stabilization_order` (CLI et Temporal),
      point fixe Temporal patche (`resume-harmonization-fixpoint`), saut de traduction qui
      rejoue les hashes de fenetre - 02/12

## 7. Webui W1–W9 — terminé (18–22/10)

- [x] **W1** socle (FastAPI, sessions, CSRF, rôles) · **W2** pilotage (jobs, SSE) · **W3** bible
      éditable + synonymes · **W4** relecture bilingue, audit/invalidation, export · **W5**
      durcissement · **W6** parité des actions · **W7** aide contextuelle · **W8** interface
      anglaise (autres langues générées à la demande) · **W9** refonte UI/UX (`rapport-ui.md`)
- [x] Relecture : chapitres flaggés resynchronisés, contexte d'usage, relecture en deux temps
      (brouillon soumis au juge)
- [x] Séries en webui (import avec relation, badges, héritage)

## 8. Séries littéraires — MVP terminé (21/10)

- [x] P0 socle (`0013_work_relations`) · P1 déclaration · P2 héritage du lexique (`auteur="inherited"`,
      jamais re-tranché) · P3 contexte (résumé lu à travers) · P4 webui · P5 tests
- [x] Hors MVP : decide le 02/12/2026, integre a J12 (plan section 5/J12)

## 9. Modèles, coûts, schémas de sortie, couche LLM

- [x] **Migration LiteLLM (M1–M6, 25/10)** : configuration en base (backends, modèles, rôles,
      réglages typés `app_settings`), webui admin « Modèles », SDK `litellm==1.106.3` épinglé,
      `models.yaml` supprimé (D-M29), presets de backends (D-M30), suppressions (repli de modèle,
      conflits de famille, thinking maison, carte de prix, client batch, retries applicatifs
      d'origine, reintroduits le 05/12 en couche unique applicative, D-M25 revise),
      catalogue enrichi (`models.dev`, TTL 24 h), correctifs post-bascule 25–26/10 ; décisions
      D-M1…D-M30 dans `plan-migration-litellm.md`
- [x] **Limiteur de debit LLM applicatif (05/12/2026)** : intervalle minimal strict par backend
      (`RateGate`/`RateLimitRegistry`, `src/factory/llm/rate_limit.py`), reglage global
      `llm_rate_limit_per_second` (defaut 1 appel/s, 0 = illimite) et surcharge nullable
      `llm_backends.rate_limit_per_second` (migration 0034, champ webui « Rate limit »). Registre
      partage par toutes les passerelles d'un processus (worker Temporal, gestionnaire de jobs ;
      portee **processus-local**, aucun limiteur distribue). Les retries sont **applicatifs**
      (D-M25 revise) : le SDK est emis avec `num_retries=0` et chaque tentative franchit la
      porte. Preuves : `test_rate_limit.py`, `test_factory.py`,
      `test_config_store.py`, `test_migrate.py`, `test_llm_config.py`, `test_manager.py`.
- [x] **Retries applicatifs (05/12/2026, D-M25 revise)** : `num_retries=0` cote SDK ;
      couche unique dans la passerelle (`_send_request`), transport injecte et replis
      compris. Seules les pannes transitoires sont rejouees (408/409/425/429/5xx,
      connexion, timeout) ; 400/401/403/404/422, auth, `ReasoningMandatory`,
      `JsonSchemaUnsupported`, `BudgetExceeded`, sorties inexploitables et annulation ne
      le sont pas. Backoff exponentiel borne + jitter, `Retry-After` (secondes ou date
      HTTP) plafonne. Apres epuisement : `LlmTransportError` (jamais
      `LlmResponseError`), suffixe `(tentatives: N)`. Reglages admin `llm_max_attempts`
      (1..15, defaut 3), `llm_retry_base_delay_s` (defaut 1 s), `llm_retry_max_delay_s`
      (defaut 30 s). Preuves : `test_client.py`, `test_llm_client.py`, `test_rate_limit.py`,
      `test_inflight.py`, `test_config_store.py`, `test_factory.py`.
- [x] Prix via la carte du SDK ; budget 90/100 % ; CLI `cost` ; remise batch
- [x] Schémas de sortie (F1–F15), `output_mode`, `max_token` par rôle, sorties tronquées refusées
      et réparées, prompts `v5` (`v1`–`v4` figés), `MAP_INPUT_VERSION=2`, `STYLE_INPUT_VERSION=3`
- [x] Fenêtrage dynamique du juge (lots contigus bornés par contexte du modèle, `max_token`,
      réserve de raisonnement) — 26/10
- [x] **Juge sur snapshot 02/12/2026 (D-J18)** : `qwen/qwen3.8-flash` inutilisable
      (600-850 s/appel, erreurs repetees pendant les campagnes du 02/12) -> role `judge` =
      **`deepseek/deepseek-v4.1-flash-1017`**, thinking coupe, backend `bk_8257aa914bdc`,
      `max_token:32768`, `output:json_schema` (spec effectif en base
      `bk_8257aa914bdc:deepseek/deepseek-v4.1-flash-1017|thinking:off|max_token:32768|output:json_schema`).
      Fumee via la passerelle : JSON analysable en ~10,9 s, 1,29e-05 USD. D-M9 satisfait :
      deepseek est une autre famille que le traducteur `z-ai/glm-5.3-flash` (garde-fou porte
      par l'admin, pas par le code). H8/V-9, la requalification kappa et l'A/B seconde chance
      se mesurent avec ce juge ; les mesures anterieures doivent nommer leur juge.
- [x] **`.venv` racine repare (02/12/2026)** : le paquet `litellm` du `.venv` racine etait
      une installation tronquee (`litellm.__file__` valait `None`). Repare par `uv sync` puis
      `uv sync --reinstall-package litellm` ; `litellm.__file__` reel et version 1.106.3 via
      `importlib.metadata`, `uv run translate-factory --help` sort en 0, `pyproject.toml` et
      `uv.lock` inchanges, 52 tests de configuration passent. Les venvs de worktree etaient
      sains. Note : d'autres paquets ont pu etre silencieusement abimes, suggerer
      `uv sync --reinstall` en cas d'anomalie ailleurs.
- [x] Seconde chance sur les segments flaggés : rôle `second_chance_translator`, gate
      `second_chance_enabled` **off par défaut**, tentative guidée unique, re-QA complet, phase
      différée et groupée, garde anti-écrasement — 22–23/10
- [!] Bascule du juge au fenêtrage dynamique : les clés historiques ne sont pas reprises ; une
      reprise après déploiement re-juge ses fenêtres — **à annoncer avant le pilote**
- [!] Changer le modèle de l'écrivain re-traduit tout le corpus (invariant 6) — **à annoncer avant le
      pilote**
- [x] **Options de thinking croisées avec un fournisseur réel** (28/10, OpenRouter, sondes) : le
      champ `thinking` (objet) y est **ignoré** — coupure (`{type: disabled}`) et budget
      (`{budget_tokens}`) sans effet mesuré (budget 500 → 7 903 tokens de raisonnement). Seul
      `reasoning_effort` (paramètre OpenAI top-level) agit : `none` = 0 token, `low` = borné.
      Posé : `judge=none`, `glm=low`. `tool_choice` (objet) refusé en mode thinking côté Alibaba →
      `output_mode=json_schema` pour `namer`. Instruit le 02/12/2026 (voir §16) : surface
      `/responses` du SDK (mcp epingle) et rendu des couts (corrige).
- [x] Gates VRAM / residence des poids + KV caches / template Nemotron : **non applicables** et
      clos comme tels (doctrine : aucun hebergement LLM dans ce projet, les modeles sont appeles
      par API).
- [x] Metrique de bascules (nombre de changements de modele en cours de run) : livree le
      02/12/2026 (`ModelDriftGuard.model_switches`, `jobs.result.model_switches`, warning
      seul, voir §15) ; non requise pour la validation actuelle.
- [ ] A/B qualite/cout du fenetrage dynamique contre le mode fixe 25
- [ ] **Seconde chance — avant activation par défaut** : A/B avec le gate ouvert (taux de flaggés
      resolus sans humain, cout par segment accepte, MQM en aveugle) + recalibration du juge.
      Premier A/B le 02/12/2026 (23 fenetres, juge substitue) : porte a 0,05 inatteignable
      (0/23 selectionnee, gain brut moyen +0,0097 non significatif) ; activation non justifiee.
- [x] Docs : `architecture.md` §8.2/8.3 (déjà à jour), `deployment.md` (inventaire des
      variables), `implementation-plan.md` (`models.yaml`, `httpx`) - alignés 01/12
- [x] **Raisonnement effectif résolu avant le `spec` (D-J34, 05/12/2026)** :
      `resolve_effective_reasoning` (`src/factory/llm/roles.py`) pose une borne sûre
      quand un rôle porte un profil de raisonnement sans borne explicite : profil
      `budget_tokens` sans budget → **20 %** de `min(max_output_tokens, max_token)`,
      borné par `[min, max]` publiés et strictement sous le plafond ; profil `effort`
      sans effort → plus bas palier publié (par rang, `none` préféré en dernier) ;
      `toggle`/inconnu → aucun défaut ; `thinking: false` → aucun levier ; une valeur
      explicite n'est jamais écrasée. Appliqué **avant** `.spec` (provenance et clés
      d'idempotence), y compris surcharge dev et aperçu d'impact ; planificateurs
      alignés (réserve du juge = budget effectif, fenêtrage traducteur déduit la
      réserve quand un budget est posé). Rayon d'action live sur la configuration
      courante : **0 rôle changé**. Preuves : `tests/unit/test_effective_reasoning.py`,
      `test_config_store.py`, `test_judge_batching.py`, `test_translate_windowing.py`.
- [x] **Garde de raisonnement de l'admin Modèles (D-J35, 05/12/2026)** :
      classification profile-aware unique (`roles.reasoning_compatibility`, partagée
      validation de sauvegarde / catalogue / API web) : `budget_tokens` compatible /
      borne dure, `effort` indicative / borne douce, `toggle` compatible sauf
      désactivation refusée (`mandatory`, `can_disable: false`, `disable: false`),
      profil inconnu incompatible. Badge « non compatible » (et « indicative ») sur la
      liste et le dialogue ; sauvegarde d'un rôle **bloquée** avec message
      profile-aware dès qu'un raisonnement est demandé sur un modèle non bornable ;
      raisonnement imposé toujours bloqué. `thinking: None` (héritage) reste autorisé
      sur profil inconnu — choix de compatibilité assumé, l'UI le badge quand même.
      Preuves : `tests/unit/test_roles.py`, `test_catalog.py`, `test_config_store.py`,
      `tests/web/test_llm_config.py`, `webui/tests/models-reasoning-guardrail.test.tsx`.
- [x] **Résilience à la troncature du juge (D-J36, 05/12/2026)** : sur
      `LlmTruncatedError`, plus de division de lot par longueur : **un seul** rejeu
      `thinking=False` (clé d'idempotence dérivée `sans-pensée`, provenance
      `without_thinking`, mémoïsé — une reprise ne refacture rien), puis
      `JudgeUnavailableError` borné (`truncated`/`schema`/`response`). La division de
      schéma des lots divisibles est conservée ; un singleton en dégradation de schéma
      devient indisponible. Le pipeline continue avec `judge_result=None`, persiste la
      traduction, `score=None` (jamais de `1.0` fabriqué), marque bornée
      `{"unavailable": "<raison>"}` et un avertissement `judge_unavailable` en UI ;
      `is_better` ne laisse jamais un candidat non noté remplacer une référence notée ;
      un re-juge réussi remplace la marque. La passe de confirmation suit le même
      repli borné (défaut conservé si échec). Les pannes transport/5xx/auth propagent.
      Preuves : `tests/unit/test_judge_batching.py`, `test_judge.py`,
      `test_routing.py`, `test_flag_reasons.py`, `tests/web/test_review.py`,
      `tests/integration/test_translation_pipeline.py`,
      `webui/tests/review-flag-reasons.test.tsx`.
- [x] **Plan de modèles guidé par slots de capacité (06/12/2026)** : choix **manuel**, sans
      preset ni dérivation depuis les rôles courants — un plan neuf est **vide**. 4 slots +
      seconde chance optionnelle : `translator` → `translator` ; `judge` → `judge`,
      `reviewer`, `council` ; `naming` → `namer` ; `utility` → `extractor`, `summarizer`,
      `analyst`, `chapter_rule_generator` ; `second_chance` → `second_chance_translator`
      (repli sur le slot `translator` s'il est vide). Persistance : **une valeur JSON** dans
      `app_settings` (clé `model_plan`, version 2 additive : `thinking` tri-état par slot,
      tolerance v1 au chargement sans réécriture), **aucune migration**. API :
      `GET/PUT /api/llm/model-plan` (le PUT est **inerte** : aucun rôle écrit,
      `config_version` inchangé), `POST /api/llm/model-plan/preview` (**aperçu non
      persistant**, même corps que le PUT) et `POST /api/llm/model-plan/apply` (**atomique** :
      `role_impact`/garde D-J35 et échelle d'effort validées **avant toute écriture**, rôles
      surchargés ignorés, autres paramètres du rôle conservés, un seul bump de
      `config_version` si un `spec` change, plan vide = no-op) ; entrées d'audit
      `llm.model_plan.saved` / `llm.model_plan.applied`. Avertissements **non bloquants**
      (famille juge/traducteur, nommage/juge, seconde chance identique ou même famille +
      conseil statique, `reasoning_toggle_unbounded`) sauf erreurs bloquantes
      `reasoning_incompatible` (réglages **projetés** du rôle : profil publié incompatible,
      ex. `toggle` + `reasoning_effort`, et échelle d'effort refusée — même validation que
      `role_impact`/`save_role`) et `selection_unavailable` ; famille dérivée du préfixe
      fournisseur, jamais devinée (famille inconnue = aucun avertissement de famille). Webui :
      onglet « Plan de modèles » de l'écran admin Modèles (sélecteurs alimentés par le
      catalogue des backends activés, rôles courants vs plan, avertissements, Enregistrer vs
      Appliquer avec confirmation d'invalidation, réglages avancés = surcharges par rôle +
      lien vers l'éditeur par rôle, sélections indisponibles désactivées, i18n). Preuves :
      `tests/unit/test_model_plan.py`, `tests/web/test_model_plan.py` (40 tests ciblés),
      `webui/tests/model-plan.test.tsx` ; suite complète **2728 tests backend** et
      **116 tests webui** verts, build/i18n OK. Ne pas confondre avec l'éditeur par rôle
      existant : le plan ne remplace pas les réglages fins, il propage le couple
      backend/modèle et le `thinking` tri-état du slot (inherited/on/off) aux rôles du
      slot.
- [x] **Plan de modèles : aperçu live + vocabulaire de borne unique (06/12/2026)** :
      `POST /api/llm/model-plan/preview` (même corps que le PUT, **non persistant** : aucun
      `app_settings`, aucun rôle, `config_version` inchangé, aucun audit) renvoie la même vue
      et les mêmes avertissements, conflits projetés compris. L'UI l'appelle **débouncée**
      (~400 ms) à chaque sélection/surcharge, affiche immédiatement le badge et l'avertissement
      `toggle` dérivés localement, et ignore les réponses obsolètes (séquence). Vocabulaire
      aligné : `bound_kind` (`hard` budget / `indicative` effort / `on_off` toggle / `none`),
      `can_disable`, `can_bound_reasoning` (borne graduée seulement) ; badges « hard bound »,
      « indicative bound », « on/off only », « incompatible » — un toggle n'est **jamais**
      dit « borné » ; texte `reasoning_toggle_unbounded` = « on/off only: thinking ON is
      unbounded… ». Preuves : `tests/unit/test_roles.py`, `tests/web/test_llm_config.py`,
      `tests/web/test_model_plan.py` (aperçu non persistant, conflits projetés),
      `webui/tests/model-plan.test.tsx` (live avant Save, badges, debounce/race).
- [x] **Déployé (06/12/2026, constat corrigé)** : le plan de modèles (structure initiale,
      persistée v2) est fusionné dans `litellm` et le conteneur `tf-web` tourne l'image live
      `translation-factory:litellm-1f9265e`, qui l'inclut. La structure équilibrée v3
      ci-dessous **n'est pas** dans cette image. Aucune migration : le plan reste une valeur
      `app_settings` (`model_plan`), donc aucun changement de configuration de production.
- [x] **Plan de modèles : thinking tri-état par slot et éditeur par rôle avancé (06/12/2026)** :
      chaque slot porte un `thinking` **tri-état** (`null`/`Inherit` par défaut = conserver le
      thinking stocké du rôle, `true` = forcer la pensée, `false` = la couper). Le tri-état
      voyage tel quel dans le corps d'enregistrement et dans l'**aperçu live** ; le changer
      **seul** déclenche l'aperçu (~400 ms). `Off` est une **borne dure** : l'application efface
      `reasoning_effort`/`reasoning_budget` du rôle dans la même écriture (l'échelle d'effort
      reste stockée mais inerte) ; sur un profil on/off, `On` est **non borné** (avertissement
      `reasoning_toggle_unbounded`), et l'avertissement est **masqué** en `Off`. Changer de
      modèle conserve le tri-état explicite. Un slot `second_chance` vide hérite du modèle
      **et** du `thinking` du slot `translator` ; un `Inherit` hérité laisse chaque rôle garder
      son thinking stocké. Persistance `model_plan` **v2** (champ additif `thinking`), lecture
      **tolérante v1** (champ absent = Inherit, aucune réécriture avant le prochain Save),
      aucune migration. Application atomique inchangée : `Apply` utilise le **plan persisté**
      (Save requis, bouton **désactivé tant que le plan local est modifié**). Webui : l'onglet
      principal « Rôles » est **supprimé** ; l'éditeur par rôle s'ouvre en **vue dédiée** depuis
      l'action « Advanced settings » du plan (« Open the per-role editor »), avec retour
      « Back to the model plan » ; tous ses réglages restent disponibles (modèle, thinking,
      effort, budget, max_token, température, échelle d'effort, output_mode, test, impact), et
      les surcharges par rôle du plan sont conservées. Preuves : `tests/unit/test_model_plan.py`
      (tri-état par défaut, projection Inherit/On/Off), `tests/web/test_model_plan.py` (apply
      Off/On/Inherit, seconde chance, plan v1 toléré, bump unique, conflits projetés),
      `webui/tests/model-plan.test.tsx` (tri-état persisté, aperçu, borne Off) et
      `webui/tests/models-roles-advanced.test.tsx` (onglet retiré, vue dédiée, édition par rôle).
- [x] **Plan de modèles : structure équilibrée 2 slots + seconde chance (06/12/2026)** :
      le plan passe de 5 slots à la structure **équilibrée** choisie par l'opérateur —
      `main` → `translator`, `extractor`, `summarizer`, `analyst`, `chapter_rule_generator`,
      `namer`, `reviewer`, `council` (un modèle pour traduction + utilitaires + nommage/
      relecture/conseil) ; `judge` → `judge` (famille différente de `main`, avertissement
      **non bloquant**) ; `second_chance` (optionnel) → `second_chance_translator`, repli sur
      le modèle de `main` s'il est vide (avertissement non bloquant si identique/même
      famille). Sélection **manuelle** conservée (aucun preset), thinking tri-état par slot,
      aperçu live, surcharges par rôle et éditeur avancé inchangés. Les avertissements de
      famille comparent désormais juge/`main` et seconde chance/`main` ; le compromis du
      mode équilibré (`main` sert aussi `namer`/`reviewer`/`council`, indépendance réduite au
      regard de D-J35) est un **choix opérateur assumé, documenté sans avertissement**.
      Persistance `model_plan` **v3** : lecture **tolérante** des anciens plans
      (v1/v2) sans migration —
      `main` lu depuis l'ancien slot `translator`, `judge`/`second_chance` inchangés,
      `naming`/`utility` **ignorés** (les rôles gardent leur modèle courant jusqu'à
      l'application) ; réécriture en v3 au prochain *Enregistrer*. Preuves :
      `tests/unit/test_model_plan.py`, `tests/web/test_model_plan.py` (mapping, apply,
      surcharges, avertissements, repli, tri-état, aperçu, tolérance ancien plan, plan vide),
      `webui/tests/model-plan.test.tsx`. **Non déployé** (branche `feat/model-plan-balanced-slots`).
- [!] **Non déployé (06/12/2026, HEAD `8cea1ad`)** : la structure équilibrée du plan, la
      séquence pipeline serveur, la QA déterministe multilingue, l'hygiène/statut du juge
      et les ajouts bible (occurrences, relecture, multi-modèles, qualité) sont fusionnés
      dans `litellm` mais **ne sont pas déployés** ; le conteneur `tf-web` tourne
      `translation-factory:litellm-1f9265e`, image antérieure (elle inclut le plan v2 et
      l'éditeur avancé, pas ces lots). Aucune migration.
- [!] **Non déployé (constat 05/12/2026, historique)** : les trois changements ci-dessus sont
      fusionnés dans `litellm` à HEAD `9aedb16` mais **ne sont pas déployés** ; le conteneur
      `tf-web` tournait alors l'image précédente `translation-factory:litellm-f602ea3` (qui
      contient les quatre correctifs antérieurs). Aucune migration, aucun changement de
      configuration de production. *(Image live depuis remplacée — voir le constat du 06/12.)*

## 10. Étapes opérateur / hors code (un seul endroit)

- [ ] Calibration du juge sur jeu annoté (voir J1/J2) — voie V-16 : `translate-factory
      annotate-export` (feuille aveugle) → remplissage `human` — **par proxy
      `anthropic/claude-sonnet-5.5`** (`annotate-fill`, délégation opérateur du 29/10, D-P2 ;
      relecture humaine reste souhaitable) → `annotate-merge` →
      `translate-factory calibrate` / `POST /api/calibrate` ; **juge courant au 02/12/2026 :
      `deepseek/deepseek-v4.1-flash-1017`** (D-J18), toute mesure anterieure doit nommer son
      juge ; requalification D-J19 faite sur ce juge (kappa test 0,138, PAS eligible vs
      garde 0,30), la relecture humaine du jeu reste l'etape ouverte ; D-J20 gemini
      `google/gemini-3.1-pro-preview` mesure (kappa test 0,041 barre majeure, 0,087 E.6,
      ECE 0,847, PAS eligible) ; D-J21 gpt-6.1-sol
      mesure (kappa test -0,011 barre majeure, 0,061 E.6, ECE 0,693, PAS eligible) :
      panel clos, deepseek reste le plus proche sur la barre majeure, gpt a la meilleure
      calibration, juge configure et seuils inchanges, controle humain obligatoire ;
      D-J23 juge = traducteur glm-5.3-flash mesure (kappa test -0,059 barre majeure,
      sensibilite 0/11, acceptation 96,7 %, PAS eligible) : le kappa bas vient de la
      classe rare et du laxisme du juge, pas du mapping

**Backlog juge (apres tout le travail independant du juge)**

- [ ] **Statut : OPEN, parke par D-J33 (05/12/2026, avis consultatif durable).** Aucun juge teste n'est
      eligible vs kappa test 0.30 / ECE 0.10 ; le controle humain reste obligatoire
      et le juge est en **avis consultatif seulement** depuis D-J26 (04/12/2026),
      etat de production cible fixe par D-J27 (04/12/2026) : aucune porte autonome,
      aucun changement de seuil/modele/prompt/passes sans rubrique experimentale
      pre-enregistree et approbation operateur. D-J28 (04/12/2026) a teste la
      rubrique v7 et l'a close negative pour l'eligibilite (ECE 0,26-0,36 partout),
      positive pour le design de severite, sans promotion. D-J29 (04/12/2026) a
      clos la calibration de confiance post-hoc comme negative (ECE test/challenge
      0,2565 / 0,2546 pour v7-1), sans integration ; D-J30 (04/12/2026) a applique
      l'avis consultatif au routage (le juge ne repare plus, seuls les controles
      deterministes bloquants reparent) ; D-J31 (05/12/2026) a execute
      l'experience v8 (confiance par segment) et l'a close **run_invalide** par
      defaut de harnais (segments candidate-only omis, validite tout-ou-rien),
      pas comme negatif scientifique ; D-J32 (05/12/2026) a execute le
      pre-enregistrement v8.1 (reparation des payloads) et l'a clos
      **negatif_clair** (BSS < 0 sur test et challenge, ECE > 0,20), ce qui
      ferme la voie de l'elicitation de confiance par segment. D-J33 (05/12/2026)
      a tranche la decision operateur : le juge est en **avis consultatif durable**
      (etat cible, pas un repli temporaire), sans porte autonome ni reparation
      automatique ; production inchangee (`deepseek/deepseek-v4.1-flash-1017`,
      3/10 passes, seuils `kappa >= 0.30` / `ECE <= 0.10`). Le backlog est
      **OPEN mais parke** : v8/v8.1 closes, aucune autre experience juge sur la
      feuille de route sans une nouvelle decision operateur explicite et une
      nouvelle hypothese pre-enregistree ; ne pas rejouer v8/v8.1 ni leurs
      variantes cosmetiques.
      Origine : D-J19 (`deepseek/deepseek-v4.1-flash-1017`, kappa test 0.138 / ECE 0.715),
      D-J20 (`google/gemini-3.1-pro-preview`, 0.041 / 0.847), D-J21
      (`openai/gpt-6.1-sol`, -0.011 / 0.693), D-J23 (juge = traducteur
      `z-ai/glm-5.3-flash`, -0.059 / 0.746). hy4-flash a ete arrete par decision
      operateur, sans chiffres ; `tencent/hy4` n'a deliberement pas ete lance.
      Preuves recentes : D-J24 amendee (N = 100 : juge kappa 0.115 / ECE 0.319,
      proxy kappa -0.080, 5 repairs Opus dont le juge en attrape 1), D-J25
      (alignement de prompt negatif : aligned-1 kappa 0.414 contre 0.474) et D-J26
      (positifs de production : 7 severes dont 4/7 confirmes major/critical,
      PPV 57,1 %, 1/16 faux negatif major/critical dans les controles).
      Ce backlog ne rouvre pas les acquis : pour la calibration/adjudication du
      juge, la reference designee est Opus 5.5 depuis D-J24 ; le proxy sonnet-5.5
      reste la reference pour les autres usages (D-P2, D-J19) et la calibration
      mesuree reste acquise ; il porte sur l'enrichissement et le second annotateur
      (plus l'alignement des barres), pas sur le statut humain des labels.
- [ ] **Mise a jour D-J24 (04/12/2026, reference Opus 5.5)** : recalcul sans
      nouvel appel LLM a partir des artefacts geles. Juge configure vs Opus :
      kappa majeur **0,302** [-0,050, 0,792], ECE acceptance **0,281**
      [0,163, 0,399] ; bras 1/3/10 kappa **0,366 / 0,294 / 0,222**, ECE
      **0,251 / 0,229 / 0,244** ; Kimi kappa **0,302**, ECE **0,405**.
      **Verdict : PAS eligible** (ECE > 0,10 partout). Le kappa global du juge
      est gonflé par 25 cas dev sans positif Opus ; kappa test **0,278**
      (< 0,30), ECE test **0,343** ; les 2 seuls repairs Opus sont en test.
      J9/R1 restent ouverts. Detail : `.kilo/reports/eval-judge-opus-reference.md`
      et `artifacts/audit/2026-12-04-opus-reference/`.
- [ ] **Mise a jour D-J25 (04/12/2026, alignement de prompt negatif)** :
      aligner la requete du juge sur celle du traducteur (typographie
      avant/apres post-traitement, scene complete, desambiguisation des
      severites critical/major, NOYAU DE LA BIBLE) n'ameliore pas l'accord avec
      Opus sur les 60 cas : aligned-1 kappa 0,414 contre baseline 0,474 (delta
      -0,060, IC -0,402..0,237), aligned-3 -0,023 contre 0,366 (delta -0,389,
      IC -0,771..0,000), ECE 0,234/0,277 > 0,10. Le kappa a trois classes et le
      QWK de severite baissent ; garde de capacite en echec pour tous. Aucun
      prompt ni seuil de production modifie. Consequence : prochaines mesures =
      enrichissement en classe positive et/ou refonte de la grille, sinon juge
      consultatif seulement. J9/R1 restent ouverts.
- [ ] **Mise a jour D-J26 (04/12/2026, positifs de production)** : audit
      cas-temoin aveugle Opus 5.5. Snapshot : 17 lignes QA juge / 16 segments
      flagges distincts, 7 severes (6 major + 1 critical) et 9 mineurs, pas 15
      severes. N = 32 (16 flagges + 16 controles, 8 appels, 0 erreur,
      0,413704 USD) : 7/7 severes reels a mineur ou pire, 4/7 confirmes
      major/critical (PPV 57,1 %, Wilson 25,0-84,2 %), 3/7 degrades en mineur,
      0 fabrique ; 6/9 mineurs reels, 3/9 fausses alertes ; controles 1/16
      faux negatif major/critical (C024) et 6/16 mineur ou pire, 10/16 propres.
      kappa cas-temoin binaire 0,518, trois classes 0,367, severite 0,285 ;
      categorie exacte 10/16. Aucune claim de prevalence (1:1). **Verdict** :
      triage utile, pas une porte autonome ; reparer chaque major
      sur-reparerait 3/7 severes, accepter manquerait 1 major + 5 mineurs sur
      16 controles. Juge **avis consultatif seulement** ; hypotheses
      modele/passes/prompt/meme-modele closes negatives. Futur = refonte de
      grille avec jeu positif enrichi, ou acceptation de l'avis consultatif.
      J9/R1 restent ouverts.
- [ ] **Mise a jour D-J27 (04/12/2026, avis consultatif comme etat cible)** :
      le juge reste **avis consultatif seulement** en production cible, sans
      porte autonome, reparation automatique ni acceptation automatique ; la
      relecture humaine/Opus et les controles deterministes bloquants restent
      autoritaires. Seuils (`kappa >= 0,30`, `ECE <= 0,10`), modele
      (`deepseek/deepseek-v4.1-flash-1017`), prompt et passes (defaut 3 /
      renforce 10) inchanges jusqu'a un remplacement mesure approuve. Tout
      changement futur = rubrique experimentale avec jeu enrichi pre-enregistre,
      split test/challenge, garde de capacite et approbation explicite de
      l'operateur ; l'experience v7 est ouverte et n'est pas une decision de
      production. J9/R1 restent ouverts, aucune cloture.
- [ ] **Mise a jour D-J28 (04/12/2026, rubrique v7 close)** : rubrique v7
      testee sur 100 cas panel (39 dev / 61 test) + 32 cas de production
      (16 controles / 9 mineurs / 7 severes), 1 et 3 passes, 224 appels,
      0,916777 USD < plafond 25, 2 erreurs de passe sur une fenetre. Kappa
      barre majeure : panel 0,115 -> 0,469 ; test 0,168 -> 0,570 ; challenge
      0,518 -> 0,619. Precision majeure challenge 0,571 -> 1,000 ;
      C008/C011/C029 degrades en mineur ; 0 faux positif sur la barre majeure
      du challenge ; 3/6 repairs Opus manques, QWK plus bas, localisation
      exacte non amelioree. ECE acceptance 0,26-0,36 partout (panel
      0,317 / 0,260 ; test 0,358 / 0,292 ; held-out 0,351 / 0,304 ; challenge
      0,345 / 0,362) : garde de capacite en echec partout ; 3 passes ne
      corrigent pas l'ECE et degradent le kappa challenge (0,452 contre
      0,619) ; 1 passe est le meilleur bras. **Verdict** : negative
      experimentale pour l'eligibilite (echec ECE), positive pour le design de
      severite ; pas de promotion, juge `deepseek` avis consultatif seulement,
      seuils et passes inchanges (D-J27). Prochaines options : correction de la
      calibration de confiance (ECE) ou acceptation definitive de l'avis
      consultatif ; aucun changement de production sans calibration
      pre-enregistree passant les deux jambes et approbation explicite de
      l'operateur. J9/R1 restent ouverts, aucune cloture ; D-J19 a D-J27
      intacts.
- [ ] **Mise a jour D-J29 (04/12/2026, calibration de confiance close
      negative)** : jeu d'ajustement enrichi de 626 cas (39 dev + 587 labels
      Opus, 20 positifs dont 18 enrichis) ; test 61 et challenge 32 inchanges,
      disjoints, zero recouvrement. Verdict combine FAIL : ECE test/challenge
      0,2565 / 0,2546 (v7-1) et 0,2331 / 0,2605 (v7-3) ; kappa inchange et bon
      (0,570 / 0,619 pour v7-1) ; AUC brute 0,604 / 0,619 ; tous les bins
      peuples surestimes. Le seul map numeriquement passant est une constante
      sans competence au taux de base (0,0798 / 0,0998), non eligible et
      rapportee seulement comme plancher de prevalence ; aucun artefact de
      production eligible (`judge_calibration_v7.json` : `production_eligible =
      false`). **Decision** : juge de production en avis consultatif seulement ;
      aucun prompt v7, aucun map, aucun seuil ni passe change, aucune
      integration. Voie post-hoc close negative ; futur = refonte de la sortie
      de confiance ou acceptation de l'avis consultatif, avec calibration
      pre-enregistree et approbation explicite de l'operateur. J9/R1 restent
      ouverts ; D-J19 a D-J28, XLSum/Gutenberg et les notes de calibration
      restent intacts.
- [ ] **Mise a jour D-J30 (04/12/2026, juge consultatif applique au routage)** :
      `qa/routing.route` ne renvoie plus `repair` sur un defaut
      `critical`/`major` du juge (desormais `flagged`, score conserve) ; seuls
      les controles deterministes bloquants reparent, un echec `warning` signale
      sans reparer. `qa/routing.repair_targets` ignore les issues du juge : seuls
      les suspects deterministes ciblent des segments, sinon liste vide et
      publication `flagged`. Le comparateur operationnel de l'audit juge suit la
      meme regle. Seuils, score, statuts par segment, prompts, modele, passes et
      seconde chance inchanges ; D-J27 reste en vigueur, J9/R1 restent ouverts.
- [ ] **Mise a jour D-J31 (05/12/2026, experience v8 close `run_invalide`)** :
      experience pre-enregistree v8 (confiance par segment, severite v7) executee
      sur `deepseek/deepseek-v4.1-flash-1017` (backend `bk_f00815c91768`,
      `openrouter`), protocole `3ec03a0`, harnais `c6c9667`. Verdict fige
      **`run_invalide`** : regle d'exclusion declenchee (test 12/61 = 19,67 %
      a 0/3 > 5 %) et couverture 3/3 test 34/61 = 55,74 % < 95 % ; donc aucun
      `v8-B`, aucun second annotateur, aucune promotion, metriques non
      interpretables. Cause racine : segments presents uniquement dans la
      traduction candidate omis de `segment_acceptance`, `ParsedOutput.valid`
      tout-ou-rien, 10/40 lots panel avec au moins une passe perdue et 5 lots
      avec les trois, 25 segments a 0/3 (12 test, 13 dev) ; aucune panne
      transport/5xx/troncature, 23 payloads invalides apres 2 tentatives.
      Metriques (non interpretables) : test n=34 3/3, kappa indefini (0 repair
      Opus), ECE 0,401765, BSS -0,580058, AUC 0,656140 ; challenge n=32 kappa
      0,452055, ECE 0,310938, BSS -0,233684, AUC 0,710526 ; enrichi ECE
      0,171738, BSS -0,067539 ; panel_dev ECE 0,214583. P1 echoue (kappa test
      indefini), P2 echoue, P3 echoue (BSS), P4/P6 passent, P5 echoue
      test/dev/enrichi. Appels/cout : 489/489 payloads, 519 tentatives HTTP,
      466 ok, 23 erreur, 0 split, 0 not_run ; 1,16308054 USD sur plafond 25,
      point 80 % non atteint, `consecutive_failures` 0. Note d'environnement :
      `tf-web` recree en externe le `2026-12-05T00:49:47Z` avec l'image
      `translation-factory:litellm-94cbaaf` (demande operateur, autre agent) ;
      le harnais n'a pas ecrit la base de production. Suite : v8 close comme
      **run invalide, pas negatif scientifique**, protocole non rejouable tel
      quel ; prochain pre-enregistrement **v8.1** (interaction candidate-only /
      validite tout-ou-rien, construction des payloads et completude par
      segment, detection du defaut avant run payant), non concu ni execute ici,
      sur approbation de l'operateur. J9/R1 restent ouverts ; seuils, modele et
      passes inchanges.
- [ ] **Mise a jour D-J32 (05/12/2026, experience v8.1 close `negatif_clair`)** :
      reparation de payload pre-enregistree v8.1 (17 lignes source candidate-only
      sur 11 lots) executee sur `deepseek/deepseek-v4.1-flash-1017` (backend
      `bk_f00815c91768`, `openrouter`), protocole `5f2bc5a`, harnais `5eba140`
      (protocole v8 `3ec03a0`, harnais v8 `c6c9667` en provenance). Reparation
      deterministe (`network_calls` 0) : 489 payloads en entree, 33 modifies,
      456 identiques, 11 lots, 17 lignes source (51 occurrences), hash
      `dcf52c42...` -> `e0e6d9ff...` ; fusion 33 ecartes / 456 conserves / 33
      nouveaux / 489, idempotente. Couverture test 61/61 3/3, challenge 32/32
      3/3, panel_dev 39/39, enrichi 587/587 ; 0 exclu. Verdict fige
      **`negatif_clair`** : test kappa 0,375427 (passe), ECE 0,373934 (echec),
      BSS -0,510058 (echec, IC [-1,158970, -0,166370]), AUC 0,668132 ;
      challenge kappa 0,452055 (passe), ECE 0,310938 (echec), BSS -0,233684
      (echec, IC [-1,192677, 0,217834]), AUC 0,710526 ; ECE > 0,20 sur les
      deux jeux. Reference v7 meme population/evenement : ECE 0,358115 /
      0,345313, AUC 0,604396 / 0,619433 ; v8.1 est plus surestime que v7 sur le
      test et a un BSS negatif sur les deux jeux. P1 passe la jambe kappa mais
      le test 0,375 est 0,195 sous v7-3 0,570 (hors +/-0,10), challenge replique
      0,452 ; P2 echoue ; P3 echoue sur le BSS malgre l'AUC directionnelle
      (+0,064 / +0,092) ; P4/P6 passent ; P5 echoue test/dev/enrichi, passe
      challenge. Aucun `v8-B`, aucun second annotateur, aucune promotion ;
      J9/R1 restent ouverts. Appels/cout : 33/33 payloads, 34 tentatives HTTP,
      33 ok, 0 erreur, 0 split, 0,07148361 USD. Le protocole v8.1 prevoyait un
      plafond de 5 USD / arret 4 USD, mais le harnais a utilise le `CostGuard`
      v8 (25 / 20 USD) : ecart de harnais a corriger avant tout run plafonne
      futur, pas un echec du run. La voie d'elicitation de confiance v8/v8.1 est
      close negative et ne doit pas etre rejouee telle quelle ; prochaine etape =
      decision operateur entre (c) jeu enrichi/or avec second annotateur et (e)
      avis consultatif comme etat durable. Le defaut latent des payloads du
      panel v7 est repare dans le harnais (segments candidate-only + fenetre
      d'union) et affectait l'interpretation de v7 (pas de regle de couverture
      par segment) : lecon de harnais durable, pas bug propre a v8. Seuils,
      modele et passes inchanges ; juge en avis consultatif seulement.
- [ ] **Mise a jour D-J33 (05/12/2026, avis consultatif comme etat cible
      durable)** : decision operateur. Le juge est **avis consultatif seulement
      de facon durable**, etat cible assume et non repli temporaire. Production
      inchangee : `deepseek/deepseek-v4.1-flash-1017`, 3 passes par defaut
      (10 en renforce), seuils `kappa >= 0.30` / `ECE <= 0.10` ; les verdicts
      signalent et scorent (`flagged`) et ne declenchent jamais de reparation
      automatique ; seuls les controles deterministes bloquants reparent
      (D-J27/D-J30). Justification : v8 close `run_invalide` (D-J31, defaut de
      payload latent, pas un negatif scientifique) ; v8.1 close `negatif_clair`
      (D-J32) avec ECE 0,373934 test / 0,310938 challenge (> 0,20), BSS
      -0,510058 / -0,233684 malgre kappa 0,375427 / 0,452055 et AUC 0,668132 /
      0,710526 ; severite v7 utilisable, confiance non calibree, aucune porte
      autonome justifiee ; relecture humaine / Opus autoritaire. Avenues closes :
      elicitation de confiance v8/v8.1, panel de modeles, ablations de passes,
      calibration v1/v2, re-runs de la rubrique v7. J9/R1 restent **OUVERTS mais
      parques** (non clotures) ; tout travail futur exige une nouvelle decision
      operateur explicite et une nouvelle hypothese pre-enregistree ; ne pas
      rejouer v8/v8.1 ni leurs variantes cosmetiques.
- [ ] **Mise a jour D-J34 a D-J36 (05/12/2026, raisonnement effectif, garde admin,
      resilience a la troncature)** : trois changements fusionnes dans `litellm` a
      HEAD `9aedb16`, **non deployes** (conteneur `tf-web` toujours sur
      `translation-factory:litellm-f602ea3`). D-J34 : bornes de raisonnement par
      defaut resolues avant le `spec` (0 role change sur la configuration courante).
      D-J35 : garde profile-aware de l'admin Modeles (badge, sauvegarde bloquee).
      D-J36 : troncature du juge -> un repli `thinking=False`, puis indisponibilite
      bornee (`score=None`, marque `unavailable`), sans division de lot par longueur.
      Ces decisions ne changent ni le statut consultatif (D-J33), ni les seuils, ni
      le modele, ni les passes ; J9/R1 restent ouverts et parques. Detail et tests :
      section 9.
- [ ] **Diagnostic (D-J23, non-production).** Kappa bas persistant explique par la classe
      rare (prevalence test 0.180) et le laxisme du juge (acceptation 96.7 %,
      sensibilite 0.0 (sensitivity 0.0), confusion TP 0 / FN 11 / FP 2 / TN 48) ; le bruit
      de labels du proxy unique sonnet-5.5 est un contributeur plausible ; aucun defaut
      de code/mapping trouve. Seule asymetrie reelle : la barre majeure machine consomme
      les controles deterministes bloquants que les labels proxy ne voient jamais
      (3 faux positifs), sans expliquer le rappel nul. Detail : D-J23 et
      `.kilo/reports/judge-same-model-diagnostic.md` (`.kilo` est local, hors git).
- [ ] **Perimetre a traiter plus tard, dans cet ordre** :
      (a) enrichir le jeu annote en positifs (annoter les segments `major` bruts du juge
      plus des positifs connus ; cible 200 dont au moins 30 positifs) et stratifier
      l'echantillon sur la sortie du juge pour donner de la puissance au kappa ;
      (b) ajouter un second annotateur pour un kappa inter-annotateurs ;
      (c) aligner les controles deterministes bloquants dans les deux barres, ou les
      exclure de la barre majeure machine pour la calibration ;
      (d) conserver `deepseek/deepseek-v4.1-flash-1017` comme juge configure, conserver
      D-M9, ne pas utiliser le traducteur comme juge ;
      (e) ne changer ni seuil ni prompt. **Ne pas relancer hy4 ni tencent/hy4**
      (do not relaunch hy4 or tencent/hy4).
- [ ] **Gate** : ne traiter qu'apres la fin du travail independant du juge (J9/R1 ouverts et
      parques par D-J33). Toutes les unites listees comme bloquantes sont desormais fusionnees
      dans `litellm` : `feat/model-switch-metric` (`35d9d77`, `c639903`),
      `eval/prepass-collisions` (`45d143c`), `eval/style-drift-interval` (`b031c16`),
      `eval/v12-aligner-decision` (`95cb86c`), `chore/backup-drill-native` (`f8447b8`),
      `docs/roadmap-decisions` (`cb8a591`). Aucune unite de code ne bloque plus la suite ;
      seul le travail juge reste ouvert et parque.
- [x] Pilote de coût 20 chapitres (J1) — 29/10, résultats §13
- [x] Fumée E2E non-chinoise (J1) — 29/10 (B en→fr, C fr→en), résultats §13
- [ ] **Optionnel** : re-pilote de coût par paire + calibration `RATIO_BOUNDS` sur ja→fr **si mesure
      disponible** — `ja->fr` tourne déjà en défauts génériques (`default`, warning) et n'est **pas**
      un blocage fonctionnel ; l'absence de corpus de paire ne gate jamais le pipeline
- [x] Attestation R1 : coherence des donnees apres migration `0004` sur PostgreSQL -- **close,
      non applicable** (decision operateur du 02/12/2026) : aucune instance reelle/production du
      produit n'a jamais ete deployee, donc aucune base PostgreSQL ne porte de donnees historiques
      au niveau `0004`. A rouvrir uniquement si une telle instance venait a exister.
- [!] **Note de reconciliation des etiquettes `R1` (08/12/2026)** : la forme `R1` est
      surchargee dans les documents. (a) L'**Attestation R1** (coherence des donnees apres
      migration `0004` sur PostgreSQL) est **close, non applicable** (decision operateur du
      02/12/2026, ci-dessus et `docs/rapport.md` section 5). (b) La forme `J9/R1` employee dans
      le dossier du juge (`docs/plan.md` section 5/J9, `docs/handover-judge.md`) est un libelle
      combine dont le referent `R1` n'est pas defini separement dans les documents ; le dossier
      du juge la porte comme ouverte et parquee par D-J33. Cette note ne tranche ni ne ferme
      aucun des deux points.
- [x] Scripts de sauvegarde/restauration livres : `scripts/backup_db.sh` (`--dry-run` sans
      ecriture) et `scripts/restore_db.sh` (dump non vide, archive validee par `pg_restore
      --list`, garde de base non vide, `--force` explicite) ; procedure et exercice de reprise
      documentes dans `docs/deployment.md`
- [x] Exercice de restauration execute contre un PostgreSQL reel (02/12/2026, PostgreSQL 16
      jetable `postgres:16-alpine`, conteneur supprime ensuite) : `backup_db.sh` a produit un dump
      custom de 96 Ko avec mot de passe masque ; `--dry-run` n'a cree aucun fichier et n'a laisse
      fuiter aucun secret ; `restore_db.sh` a restaure dans une cible vide avec des comptes coeur
      identiques et `alembic_version` = `0029` ; une seconde restauration sans `--force` a ete
      refusee, puis avec `--force` elle a reussi. Ecart assume a l'epoque : l'hote `ai` n'avait
      alors pas de `postgresql-client` systeme, les scripts ont ete exerces via de fines
      enveloppes `docker exec` dans le meme conteneur jetable (memes binaires
      `pg_dump`/`pg_restore`/`psql`)
- [x] Drill de sauvegarde *natif* sur `ai` (02/12/2026, client systeme + PostgreSQL 16 jetable) :
      `postgresql-client-16` 16.16 installe par APT (deb PGDG local, sans ajout de depot) en plus
      de `postgresql-client-18` ; le drill utilise `/usr/lib/postgresql/16/bin` (major identique au
      serveur, car pg_dump 18 emet `SET transaction_timeout` que PG16 refuse a la restauration).
      Conteneur `tf-backup-drill-pg16` (`postgres:16-alpine`, sans GPU, 1 CPU / 256 Mo, tmpfs
      jetable, port `127.0.0.1:55432`, `--rm`) demarre puis supprime ; **34 controles passes** :
      `bash -n`, dry-run sans ecriture ni fuite, dump custom de 6072 octets (2 works / 2 arcs /
      2 chapters / 3 segments / 2 entities), archive validee par `pg_restore --list` (34 entrees,
      tables coeur presentes), restauration dans une cible vide avec comptes identiques et
      `alembic_version` = `0029`, seconde restauration sans `--force` refusee (garde base non
      vide), puis avec `--force` reussie, echec de dump vers cible injoignable sans `.dump` ni
      `.partial` residuel. `open-webui` et `cloudflared` intacts ; aucun secret journalise.
- [x] Unites systemd de sauvegarde (02/12) : `deploy/factory-backup.service` +
      `deploy/factory-backup.timer` (quotidien a 03:17 UTC, `EnvironmentFile`
      `/etc/factory/backup.env`, `User=factory`, destination `0700`), installation documentee
      dans `deploy/README.md` ; **non installees sur un hote**.
- [x] Sauvegarde SQLite automatisee au niveau utilisateur (08/12/2026, sans sudo) :
      `<remote-workspace>/translation-factory-data/backup_sqlite.sh`, cron `15 3 * * *`,
      `Connection.backup()` en ligne, `integrity_check=ok`, retention 14 jours, journal
      `backups/backup.log` ; les sauvegardes pre-deploiement ont ete verifiees
      `integrity_check=ok`. Les unites systemd livrees restent non installees (pas de sudo
      general ; orientees PostgreSQL, incompatibles avec la production SQLite) : blocage
      documente, pas un defaut de code.
- [x] Suite complete sur PostgreSQL (02/12/2026) : avec `FACTORY_TEST_PG_URL` sur une base
      PostgreSQL 16 fraiche, **1815 tests passes, 0 skip** ; `test_upgrade_schema_on_postgresql`
      s'execute et passe. `translate-factory migrate` va de `0001` a `0029` (`alembic_version` =
      `0029`) ; `audit_findings`, `ix_audit_findings_work_round`, `llm_roles.temperature`,
      `work_metadata`, `person_markers`, `chapter_author_notes`, `translations.prompt_fingerprint`
      presents.
- [x] Node.js user-space disponible sur `ai` : `<remote-workspace>/nodejs` (node v26.14.0,
      npm 11.21.3, `export PATH="<remote-workspace>/nodejs/bin:$PATH"`). Les checks webui
      (`i18n:bundle`, `i18n:check`, `tsc`, `test:pure`) tournent a distance ; les quatre
      passent sur `ai`.
- [ ] Projet d'évaluation M6 : accord inter-annotateurs + tests statistiques (outillage κ prêt),
      œuvre témoin + notoriété consignée (`is_witness`)

## 11. Risques à surveiller (à cocher à chaque jalon)

- [x] Coût du pilote dans les prévisions (juge séparé inclus) — mesuré §13 : juge ≈ 64–79 % des
      jetons selon la chaîne
- [x] Dérive stylistique mesurée sur échantillons à intervalles réguliers
      - 02/12/2026 (`eval/style-drift-interval`) : wpilot et wwitness sont mono-arc
        (1 arc chacun), donc l'intervalle de production (frontieres d'arcs, z-score
        |z| > 2,5 avec `style_drift_min_arcs` = 3) est inerte : 0 frontiere, 0 appel
        LLM, aucun z-score. Mesure auxiliaire par chapitre, memes bornes 8/3/200 :
        wpilot n = 20, max |z| = 2,455488 (dialogue, ch. 6), 0 derive ; wwitness
        n = 3, max |z| = 1,410601, 0 derive. Audit LLM echantillonne (role
        `analyst`, `prompts/v5/style_audit.md`, `xiaomi/mimo-v2.6-pro`, thinking on) :
        10 appels, 0,0113135598 USD, 2 verdicts `minor` (wpilot ch. 14->15,
        confiance 0,55 ; wwitness ch. 1->2, confiance 0,72) en `warning`, sans
        re-traduction. Limite : l'intervalle arc n'est pas exerce sur ces corpus
        mono-arc, et la mesure chapitre reutilise le prompt de frontiere d'arc ; la
        case porte sur cette mesure auxiliaire, pas sur une validation de l'intervalle
        de production. Artefacts : `artifacts/style-drift/2026-12-02.json` (hors git).
- [x] Qualite de la pre-passe (collisions residuelles = 0) -- alias measure 02/12/2026:
      0 table / 0 span collisions on wpilot (339 entities, 372 current aliases, 990 segments)
      and wwitness (28, 29, 143); deterministic Aho-Corasick,
      `scripts/measure_alias_collisions.py`, artifact
      `artifacts/prepass/2026-12-02-alias-collisions.md`. **PostgreSQL re-exercised
      02/12/2026**: the same pilot rows loaded into a disposable PostgreSQL 16.16
      (`postgres:16-alpine`, container removed after use) give the same
      0/0/0 counters on both works, read-only measurement
      (`artifacts/prepass/2026-12-02-alias-collisions-pg.md`). Target-form nomenclature
      collisions (A-8) are a separate metric, closed by N3.
- [ ] Biais du juge calibré (minimum `MIN_ANNOTATED = 30`, calibration 30 dev + 30 test, objectif 200)
- [x] Limites de débit fournisseur (RPM/TPM, backoff) — vécu 28/10 : fenêtres de rejet ~90 s ;
      retries SDK portés à 15 (6 essais ≈ 15 s de patience ne suffisaient pas — `MAX_RETRY_DELAY`
      plafonne le backoff à 8 s)
- [x] Modèle épinglé dans le manifeste, alerte sur changement en cours de run : `ModelDriftGuard`
      (warning seul, `jobs.result.model_drift`, dédoublonnage, fail-open) 01/12
- [ ] Faux positifs des controles `blocking` recents (sondes V-13) - `copy_of_source` promu
      `blocking` le 30/10 apres verdict `ok` zh<->en ; corpus latin->latin ferme le 02/12 ;
      decision de promotion de `target_script` / `target_language_id` en attente de mesure
      (plan §2.2)

## 12. Historique

Fusion du 22/10 : journaux M0–M7/W1–W8, `CHECKLIST-sota.md`, `CHECKLIST-multilingue.md`, rapports et
notes `STATUS_*.md` absorbés dans `docs/rapport.md`. Fusion du 27/10 : `plan-qualite-pipeline.md`,
`plan-validation-hypotheses.md`, `plan-nommage-entites.md` et `CHECKLIST-migration-litellm.md`
absorbés dans `docs/plan.md` et ce fichier. Dates clés : socle 15/10 · multilingue 16/10 · durable
16/10 · SOTA 18/10 · webui 18–22/10 · séries 21/10 · parallélisme 20/10 · pipeline complet 22/10 ·
LiteLLM 25–26/10 · nommage 27/10 · lots A, B-1…B-5, V-1…V-7, V-11 27/10 · pilote J1 28–29/10 ·
ouverture J2 (B-6 collecte + re-juge, requalification, `ThresholdSet`) + V-16 29/10 ·
durcissements post-J8 (qa checks, routage `Settings`, dérive de modèle, probe CLI, goldens
typographie, config) 01/12.

## 13. Résultats du pilote J1 (relevés E.5, 28–29/10)

Chaînes exécutées sur `pilot.db` (copie de conservation : `archive/pilot-j1-20261029.db`) :
**A** zh→fr `wpilot` (20 ch., échantillon 20, sondes 5) · **B** en→fr `wpilot-en` (20 ch.,
échantillon 5) · **C** fr→en `wpilot-fr` (21 ch. ré-ingérés depuis l'export français de A,
échantillon 3). Modèles imposés, budget 10 USD/run jamais atteint, concurrence 2 pour A puis 4.

| Mesure | A zh→fr | B en→fr | C fr→en |
|---|---|---|---|
| Segments (échantillon) | 990 (20/20) | 325 (5/20) | 420 (3/21) |
| Statuts finaux | 928 acc. · 62 fl. (**6,3 %**) | 304 · 21 (**6,5 %**) | 380 · 40 (**9,5 %**) |
| Part du juge (jetons) | **79,2 %** | 63,8 % | 70,8 % |
| Appels LLM (bench) | 1 284 | 397 | 406 |
| Durée bench | ~10 h (conc. 2) | 1,7 h (conc. 4) | 1,1 h (conc. 4) |
| Extrapolation 20 ch. | ~1 284 appels / ~10 h | 1 588 appels / 6,8 h | 2 842 appels / 7,8 h |
| V-8a (passes avec `issue_keys`) | 360/360 | 120/120 | 130/130 |
| Bible gelée | v88 · 339 ent. · 636 déc. | v108 · 352 · 419 | v120 · 564 · 509 |

- **Cout reel** : **11,2 USD** sur la cle OpenRouter (1,59 -> 12,77 sur 50) - dont une part de
  gaspillage (boucles de raisonnement a 131 072 tokens, re-jeux de mise au point). Le compteur
  applicatif restait a 0 $ (D-M22, modeles hors carte) : **ecart clos le 02/12** - plafond de
  tokens optionnel `budget_token_cap` (`int | null`, desactive par defaut, ordre 11) et
  avertissement unique par run quand `budget_usd` est arme mais qu'un role utilise un modele
  sans cout catalogue (`BudgetExceeded` non retryable nomme le plafond) ; la deduplication de
  l'avertissement est bornee (1024 runs recents, FIFO), comportement inchange ; `test_budget.py`,
  `test_config_store.py`.
- **Pré-passe** : 0 entité non décidée, 0 repli « identité » persisté, 0 `keep` silencieux
  (A-7) ; collisions résiduelles 3–5 et incohérences composées 11–43 tracées au gel (A-8/A-9) ;
  19 résumés de chapitre sur 20 pour A (un chapitre sans segments propres au découpage).
  Mesure alias source du 02/12/2026 : **0 collision de table et 0 collision d'étendue** sur
  `wpilot` et `wwitness` (`artifacts/prepass/2026-12-02-alias-collisions.md`) ; les 3–5
  ci-dessus sont des collisions de **forme cible** (métrique distincte, close par N3).
  Re-mesure PostgreSQL du 02/12/2026 (memes lignes pilote, PostgreSQL 16.16 jetable) :
  **0/0/0** sur les deux oeuvres (`artifacts/prepass/2026-12-02-alias-collisions-pg.md`).
- **E-5b observé** (B) : crédits « Translator: Strivon, Ash / Editor: Geoffrey_, Lancent » ingérés
  comme récit **et** comme entités (« Ash Strivon » / `namer : transliterate`, « Geoffrey_ » et
  « Lancent » / `keep` tracé). Défaut documenté, non corrigé.
- **Anomalies de traduction** : ids hors fenêtre (1 × A), segments manquants (3 × B) — repris par
  la validation d'alignement + requête bornée sur les manquants ; rondes de réparation
  (B : 10, C : 6 ; A non agrégé, ex. ch. 2 : 19 segments réparés).
- **Accidents de mise au point** (11 jobs en échec, chacun diagnostiqué ; les correctifs ont
  chacun leur non-régression) : verrou SQLite progression (job 1) → `_Gate.progress` au mieux +
  WAL + reports après commit ; troncatures sur plafond maison 16 384 (jobs 2, 6) → **retrait de
  tous les `max_token`** ; fenêtres 429 ~90 s (jobs 3–5) → retries SDK 15 avec backoff ; boucles
  de raisonnement 131 072 (jobs 6, 10, 17) → `reasoning_effort` + replis « réparation à message
  resserré » ; `tool_choice` refusé en mode thinking (job 13) → `output_mode=json_schema` pour
  `namer` ; verrou SQLite du parallélisme des sondes (job 10) → commit par appel.
- **Reste ouvert** : jeu annoté 60 segments (30 dev + 30 test) et œuvre témoin peu diffusée
  (V-16 à construire avant toute annotation) ; confidentialité du compte OpenRouter (côté
  opérateur) ; dérive du compteur budgétaire (ci-dessus).

## 14. Stage 1 — évaluation « réparation ciblée » vs « re-traduction » (29/10 soir)

Cahier des charges opérateur (29/10 soir) — protocole `docs/plan.md` Annexe E.9, décisions
E.17.4 bis/ter/quater (`docs/plan.md` §4.5). Projet d'évaluation, **pas un patch pipeline** :
aucune constante de `qa/routing.py` touchée, `judge.md` non édité.

- [x] Outil livré : `evaluation/repair_eval.py` + CLI `repair-eval` — sélection déterministe
      (pools culture [notes de risque du pré-passe] / hard [défauts du juge ou confiance < 0,7],
      triviaux exclus, aller-retour, garde ≥ 3 par moitié dev/test) ; routes réelles de la
      pipeline (`repair_window` vs `analyze_scene` + `translate_window`, même contexte assemblé,
      difficulté C2.2 sur le chapitre entier) ; score `anthropic/claude-sonnet-5.5` (rôle
      `annotator`, grille `judge.md` avec contexte) ; verdicts H1-H4 mécaniques (échec dès
      `minor`) ; arbitrage chiffré (taux de rejet, victoires appariées, score de gravité) ;
      rapport `artifacts/eval/repair-eval-<œuvre>.md` + `.json` + trace `llm_calls`
      (`run_id=repair-eval-<œuvre>`) — `tests/unit/test_repair_eval.py` (6 tests)
- [x] **Exécution sur `wpilot`** (50 segments zh→fr) — **faite le 29/10 soir** (300 appels
      journalisés, `run_id=repair-eval-wpilot` : 50 analyst + 100 translator + 150 annotator) ;
      rapport `artifacts/eval/repair-eval-wpilot.md` + `.json`. Échantillon : 50 segments
      (pools culture [notes de risque] / hard [défauts du juge ou confiance < 0,7]), plis
      dev/test par la règle figée. Résultats — rejets H1-H4, **barre `major`** (E.17.4 bis
      révisé le 29/10 ; colonne stricte = mesure comparative `minor+`) :

      | route | rejets (major) | strict (minor) | H1✗ | H2✗ | H3✗ | H4✗ | gravité moy. |
      |---|---|---|---|---|---|---|---|
      | publiée (base) | 5/50 (0,10) | 40/50 | 4 | 2 | 0 | 0 | 1,72 |
      | réparation ciblée | **4/50 (0,08)** | 39/50 | **3** | **1** | 0 | 0 | **1,70** |
      | re-traduction | 8/50 (0,16) | 37/50 | 6 | 2 | 0 | 0 | 1,82 |

      Apparié : 17 victoires réparation, 13 re-traduction, 20 égalités.
      **Arbitrage final : réparation ciblée** — meilleure sur tous les axes opérationnels
      (rejets, H1 sens, H2 terminologie, gravité) et gagnante de l'appariement ; elle dépasse
      aussi la base publiée (4 vs 5 rejets). En barre stricte comparative, la re-traduction
      reste la plus « propre » au sens large (37 vs 39/40 segments sans aucun défaut minor+) :
      la réparation répare le sens mais laisse des maladresses locales. Toutes les défaites
      `major+` sont de sens/terminologie (H1/H2) — fluidité et ponctuation ne dépassent
      jamais `minor` sur cet échantillon.
- [x] **Seuils d'acceptation tranchés le 29/10 (E.17.4 ter)** : barre de rupture des tests H
      fixée à `major` (décision opérateur, second tour) — alignée sur la sémantique E.6 de
      `judge.md` (seul `major`/`critical` rend une sortie inacceptable). Sous l'ancienne barre
      `minor+`, les deux routes rejetaient > 50 % d'un échantillon volontairement dur et
      l'arbitrage donnait la re-traduction : la barre est un réglage d'acceptation, pas une
      mesure de qualité absolue. `judge.md` **n'a pas bougé** (définitions inchangées) —
      aucun extrait à livrer.
- [ ] Livrable conditionnel : extrait de `judge.md` à jour **si et seulement si** des seuils
      ont bougé

## 15. Durcissements post-J8 (01/12/2026)

- [x] `qa_results.checks` canonique : décodeur partagé `db/qa_payload.py`, écriture JSON native,
      lecteurs unifiés (plus de double encodage)
- [x] Constantes de routage QA dans `Settings` (poids 25/5/1/0, échec 10,0, confiance 0,6,
      mineur 3), lues par `qa/routing.py` et `qa/thresholds.py`
- [x] Garde de dérive de modèle aux frontières d'étape (`ModelDriftGuard`, `warning` seul,
      `jobs.result.model_drift`, dédoublonnage, fail-open)
- [x] Compteur de commutations translator/judge aux frontieres d'etape
      (`ModelDriftGuard.model_switches`, `jobs.result.model_switches`, warning seul) 02/12
- [x] CLI `probe` (dix sondes) et rapports JSON uniformes `artifacts/probes/<work>/<date>.json`
      (V-10a)
- [x] Goldens de typographie par profil (`fr`, `en`, `other`) : sortie exacte + idempotence,
      garde CRLF
- [x] Inventaire des chemins de configuration aligné (`deployment.md`, `implementation-plan.md`,
      `plan-ingestion-txt.md`)

## 16. Validation des surfaces fournisseur (02/12/2026)

Modele de validation : `deepseek/deepseek-v4-flash` (OpenRouter, live). Choix :
modele texte standard, present a la fois dans le catalogue OpenRouter et dans la
carte `model_cost` du SDK, et le moins cher des modeles texte avec
`reasoning_effort` au taux combine entree+sortie ($0.12 + $0.17 par million de
tokens constate chez OpenRouter, contre $0.10 + $0.20 pour le contributeur le
plus proche ; `:free`, `:batch`, contributeur, extraction et modeles hors carte
SDK exclus). Budget : 4 appels payants factures (6 tentatives), sortie <= 64
tokens par appel, cout constate < 0,001 USD.

| Surface | Verdict | Modele | Appels | Cout |
|---|---|---|---|---|
| chat via `LlmGateway.complete_text` -> `litellm.acompletion` | works ; `llm_calls` porte l'usage (11 in / 2 out) ; cout fournisseur journalise (voir rendu des couts) | `deepseek/deepseek-v4-flash` | 1 | ~0,0000014 USD (fournisseur) |
| `/responses` via `litellm.aresponses` | works with `mcp==2.2.0` pinned in `pyproject.toml`/`uv.lock` ; sans ce paquet, BLOCKED (litellm 1.106.3 importe `litellm.responses.mcp.*` avant de lire `_skip_mcp_handler`) | `deepseek/deepseek-v4-flash` | 1 | ~0,0000014 USD |
| rendu des couts (`client.sdk_cost`) | fixed : precedence `usage.cost` -> `usage.cost_details` -> parametres caches du SDK -> `litellm.completion_cost` avec l'id fournisseur d'origine -> `None` si inconnu ; cout inconnu : `llm_calls.cost_usd` reste 0,0 et un avertissement unique par run/modele est journalise | n/a | 0 | n/a |
| `reasoning_effort` | works ; `reasoning_effort=low` accepte (23 tokens de sortie, raisonnement compris) | `deepseek/deepseek-v4-flash` | 1 | ~0,0000052 USD (tarif live) |
| privacy OpenRouter | non verifiable par API ; `/api/v1/auth/key` n'expose aucun champ privacy/training | n/a | 0 | 0 |
| cache carte SDK | pas de TTL ; carte chargee a l'import, mutation visible dans le processus, processus neuf recharge | n/a | 0 | 0 |

Constats :

- Cout : fixe. `client.sdk_cost` lit d'abord le cout explicite du fournisseur
  (`usage.cost`, puis `usage.cost_details`, puis les parametres caches
  `llm_provider-x-litellm-response-cost` des reponses chat et Responses), puis
  retombe sur `litellm.completion_cost` interroge avec l'**id fournisseur
  d'origine** (plus le `openai/<modele>` force sur le fil), et rend `None`
  quand le cout reste inconnu. Un cout inconnu n'ecrit jamais un 0 silencieux
  comme s'il etait mesure : `llm_calls.cost_usd` reste 0,0 et un avertissement
  unique par run et par modele est journalise. Le budget USD redevient donc
  effectif pour les appels OpenRouter.
- Catalogue vs facture : pour `deepseek/deepseek-v4-flash`, `model_cost` porte
  0,30 / 1,20 USD par million de tokens ; OpenRouter facture 0,12 / 0,17 sur
  cette route. Quand le fournisseur rapporte son cout, c'est lui qui fait foi ;
  la carte SDK n'est plus qu'un repli.
- Paliers : `completion_cost` applique correctement les paliers quand il est
  atteint (verifie hors ligne : cache hit de `gpt-4o-mini`, palier de contexte
  de `dashscope/qwen-flash` a 300k tokens) ; ce chemin ne sert plus que de
  repli. `sdk_model_card` n'expose que les tarifs de base ; les champs de
  palier/cache restent invisibles dans l'ecran Modeles (information seulement,
  pas de facturation).
- Cache : `litellm.model_cost` est charge une fois a l'import
  (`litellm/__init__.py`, URL `model_prices_and_context_window.json`, source
  remote constatee, revision `dd0bfcf...`). Aucun TTL, aucun appel projet a
  `refetch_model_cost_map` / `adopt_model_cost_map` ; un redemarrage du
  processus recharge la carte. `catalog._models_dev_cache` a un TTL 24 h
  distinct.
- `responses` : le contrat SDK existe (`OpenRouterResponsesAPIConfig`) et
  l'appel reel rend `OK` avec usage input/output. Le protocole
  `openai_responses` du projet est utilisable parce que `mcp==2.2.0` est
  epingle dans `pyproject.toml` et `uv.lock` (litellm 1.106.3 importe
  `litellm.responses.mcp.*` avant de lire `_skip_mcp_handler`). Le paquet
  ajoute ses dependances transitives verrouillees ; `uv lock --check` passe
  sur **128 paquets**. `scripts/validate_llm_provider.py` ne signale
  `blocked_by_sdk_dependency` que si `mcp` manque.
- `llm_data_collection` + `llm_zdr` : politique par requete, decidée par
  l'operateur le 02/12/2026 (compte OpenRouter deja configure en ZDR total et
  sans reutilisation/training, mais l'enveloppe l'impose desormais elle-meme).
  Defauts : `llm_data_collection="deny"` et `llm_zdr=true`. La valeur part en
  `provider.data_collection` et `provider.zdr: true` **uniquement** pour l'hote
  exact `openrouter.ai` ou un sous-domaine `*.openrouter.ai` ; un hote trompeur
  comme `openrouter.ai.evil.example` ne recoit jamais le bloc. Les deux
  reglages desactives (`null` + `false`) n'envoient aucun bloc `provider` ;
  aucun backend non OpenRouter n'en recoit, quel que soit le reglage.

Checklist operateur privacy OpenRouter (non verifiable par API) :

1. Ouvrir https://openrouter.ai/settings/privacy.
2. Verifier les deux reglages de training (modeles payants et modeles gratuits) :
   refuser les fournisseurs qui peuvent entrainer sur les prompts.
3. Verifier le filtre de retention / data policy et, si requis, n'autoriser que
   les fournisseurs ZDR ou safety-retention.
4. Le code impose la politique par requete : `llm_data_collection` (`deny` par
   defaut) et `llm_zdr` (`true` par defaut) partent en
   `provider.data_collection` / `provider.zdr` uniquement pour l'hote exact
   OpenRouter. Desactiver les deux (`null` + `false`) n'envoie aucun bloc
   `provider`.
5. Consigner : date/heure, libelle de la cle (jamais la cle), etats des
   reglages, et la reponse `/api/v1/auth/key` (`allowed_data_regions`,
   `effective_budget`, `is_free_tier`) comme preuve de la cle utilisee.

Script reproductible :
`uv run python scripts/validate_llm_provider.py --model deepseek/deepseek-v4-flash --max-calls 3`
(lecture `.env`, aucun secret imprime, modele explicite obligatoire - aucun repli
silencieux vers un modele payant -, garde `CallBudget` devant chacun des trois
appels reseau, arret sur auth/quota, cap 8 appels).

## 17. Lots fusionnes a `669d7dc` (03/12/2026)

Etat de reference : HEAD `669d7dc` (merge de `eval/judge-second-rater-kimi` dans
`litellm`), image deployee `translation-factory:litellm-669d7dc`.

- [x] **Docs corpus** : XLSum et `laion/Project-Gutenberg` consignes comme corpus
      candidats ouverts (plan section 7 et annexe A), sans adoption, sans mesure et sans
      fermeture de J9/R1.
- [x] **Ratio a trois niveaux** (`check_ratio`, 03/12) : (1) bornes de paire
      `RATIO_BOUNDS` **inchangees**, etat `pair` ; (2) paire non calibree : defauts
      generiques par famille de scripts du source, etat `default` explicitement non
      calibre, `warning` seulement ; (3) a partir de `RATIO_ONLINE_MIN_SAMPLES = 30`
      segments **mesures**, bornes en ligne `median*0.4..median*3.0` elargies aux
      bornes de famille, etat `online` avec provenance (`state`, `samples`,
      `median`, `bounds`, `source_family`, jamais de texte brut). `ja->fr` reste en
      `default`, sans cas special et **sans blocage** ; segments courts exclus ;
      puce `RatioCalibrationChip` en anglais.
- [x] **Payloads LLM de debug** (opt-in) : reglage `llm_debug_payloads`
      **desactive par defaut**, migration **0031** (`llm_calls.request_payload`,
      `response_payload`, `request_bytes`, `response_bytes`, `thinking`), capture au
      point de transport commun, assainissement des en-tetes et cles, cap 1 MiB avec
      `truncated`, chemin d'echec SDK couvert.
- [x] **HUD live + request viewer** : compteurs LLM/appels et jobs actifs
      (`/api/live`, registre process-local, listes plafonnees a 50, totaux non
      tronques), dialogue accessible, et detail en lecture seule
      `GET /api/live/llm/{call_id}` (registre, cache borne des appels termines, puis
      base re-assainie), 4 decimales de cout.
- [x] **Operations Analytics** : page Analytics sous Operations et
      `GET /api/analytics` en lecture seule (volumes **tout temps**, qualite/cout/
      jobs/runs filtres par fenetre `days`, `work_id` optionnel valide, agregats SQL,
      aucun appel LLM, aucune migration, aucune nouvelle table).
- [x] **ETA de job** : estimation de duree restante depuis des echantillons de
      progression monotones (fenetre glissante, bornee `[0, 24 h]`, zero si total
      atteint, affichee seulement pour `running`, aucune lecture de `started_at`).
- [x] **Detail de progression d'etape** : jauges `overall`/`task` (global et tache),
      libelle `qa`, progression d'audit monotone sur les rondes de correction ;
      champs historiques `phase`/`current`/`total` conserves.
- [x] **Politique de traduction des noms par oeuvre (D-N10)** : categories
      `characters`/`organizations`/`places`, valeurs `auto` (defaut), `translate`,
      `keep`, `meaningful` ; entre dans le contexte et la cle du `namer` ; en serie,
      copie depuis le parent si l'enfant est `NULL`/`auto`, `translation_policy_origin`
      renseigne, choix local jamais ecrase ; migration **0032**.
- [x] **Nommage SOTA (D-N11, 05/12)** : la translittération mécanique (pinyin/Hepburn)
      est un **candidat** borné (forme par défaut en tête), jamais une décision en
      pré-passe normale ; le `namer` tranche **toutes** les entités encore non
      décidées ; `transliterate` doit réutiliser un candidat (hors liste ramené au
      défaut, compteur/log visibles) ; politique de noms contraignante (`keep` forcé,
      `translate` routé au conseil) ; seul le repli dégradé (prompt `namer.md` absent)
      persiste encore une décision mécanique, de façon visible. Les décisions
      persistées ne sont jamais re-tranchées (`rename-entities` ou nouvelle œuvre pour
      un backfill). `confidence` renseignée pour zh/ja après pré-passe fraîche,
      sémantique inchangée. Caveat J1 « périmètre namer vide » fermé.
- [x] **Santé système véridique (D-W5, 05/12)** : DB via `SELECT 1` ; Temporal via un
      RPC de santé borné (client éphémère) ; chaque backend LLM configuré sondé **une
      fois** en HTTP, en parallèle (toute réponse, y compris 401, prouve la
      joignabilité ; DNS/TCP/TLS/timeout/transport = `down` ; pas de sonde par
      modèle) ; états `ok`/`down`/`not_configured` distincts ; UI par backend ; global
      `degraded` si un service n'est pas `ok`. Le mono-conteneur sans Temporal affiche
      `down`, plus de faux `ok`. Mode durable = Temporal + worker + base partagée
      (`docker-compose.yml`).
- [x] **Garde dernier admin** : PATCH refuse la retrogradation/desactivation du
      dernier admin actif (409) et DELETE refuse sa suppression (409), verrou
      `FOR UPDATE` des admins actifs, UI desactive les controles concernes.
- [x] **Avertissement de prerequis d'etape** : conseil seul, jamais bloquant,
      avant les confirmations de lancement ; `btn.rerun_current` pour relancer une
      etape terminee ; donnees partielles traitees comme inconnues.
- [x] **UI vocabulaire/relations** : colonnes ENTITY/TYPE/DECISION en retour a la
      ligne au lieu de largeurs forcees, DECISION visible, type de relation toujours
      affiche sur sa ligne avec libelle localise.
- [x] **Concurrence F1/F2/F4** : sequencement strict des coutures (chapitres de
      couture hors fan-out parallele, traduits par la passe M4 ordonnee), plus de
      mutation partagee de `window_limits`, progression globale monotone jusqu'au
      total (coutures comptees une fois), compatibilite des evenements legacy.
- [x] **Patches SQLite dev 0031/0032** : colonnes de debug `llm_calls` et colonnes
      de politique `works` rejouees de facon idempotente par `SQLITE_COLUMN_PATCHES`
      (memes types/nullabilite qu'une base migree ; aucune donnee alteree).
- [x] **Provenance des appels juge (0033)** : colonnes nullables `llm_calls`
      (`job_id`, `chapter_id`, `window_id`, `pass_index`, `judge_passes`,
      `batch_index`, `hard_window_reason`) remplies par un contexte immuable
      porte par la passerelle et le journal ; patches SQLite idempotents ; aucun
      backfill, aucune UI, comportement de cout/retry/verdict inchange. La
      **mesure du taux de reussite par passe** reste ouverte.
      Verification sur `ai` : suite complete **2073 passes, 2 skips** ;
      `ruff` et `mypy` propres (**183 fichiers**).
- [x] **Verification** (03/12) : suite complete **2055 passes, 2 skips** ;
      `ruff` et `mypy` propres (**181 fichiers**) ; webui `npm test`
      **12 fichiers / 54 tests** et `npm run build` OK.
- [x] **Verification docs nommage/sante** (05/12, sur `ai`) : suite complete
      **2231 passes, 2 skips** ; `ruff` propre ; `mypy` propre (**185 fichiers**) ;
      webui `npm run i18n:bundle` puis `npm run i18n:check` verts (1286 chaines,
      74 libelles, 126 sujets d'aide, bundle a jour).
- [x] **Deploiement `ai`** : conteneur `tf-web` sur l'image
      `translation-factory:litellm-669d7dc` (id `63bc2ba89de1`), base, secret et
      artefacts conserves, migrations idempotentes (colonnes 0032 et 0031 presentes),
      HTTP `GET /` 200, `/api/live` et `/api/analytics` 401 sans session
      (attendu) ; `open-webui` et `cloudflared` intacts.
- [ ] **Restent ouverts** : panel juge / J9 / relecture humaine (adjudication
      obligatoire), second annotateur et kappa inter-annotateurs, corpus `ja->fr`
      optionnel et non bloquant, traductions multi-arcs `w001` (budget dedie),
      installation des unites systemd, autorisation de nettoyage des repertoires
      orphelins `.kilo/worktrees`, J10/J11/J12 non-MVP gates, R1 **NOT APPLICABLE**.

## 18. Lots fusionnés au 08/12/2026 (réconciliation `b701d59`)

Etat de référence : réconciliation `b701d59`, image live documentée à cette date
`translation-factory:litellm-1f9265e` (antérieure). Les lots ci-dessous sont fusionnés
dans `litellm` et **non déployés à la date de cette réconciliation** ; depuis, l'image
live est `translation-factory:litellm-69ed523` (voir §20). Les livraisons postérieures à
`b701d59` sont en §19. Les migrations `0033` (provenance des appels juge), `0034` (limite
de débit par backend) et `0035` (confirmation de la politique de traduction des noms) sont
fusionnées, voir `docs/plan.md` section 8 (et §9 pour `0034`).

- [x] **Séquence pipeline côté serveur (06/12/2026)** : le run complet n'est plus une
      chaîne en processus mais un **coordinateur serveur** — la ligne `jobs` `stage=pipeline`
      porte `__sequence__` dans `params` et sa progression dans `progress.sequence`. Il crée
      **un job enfant ordinaire à la fois** (`ingest`/`prepass`/`translate`/`audit`/`export`),
      attend son état final, avance sur `done` et échoue vite (`failed`/`canceled`) sur
      échec/annulation d'un enfant. Il réutilise `pipeline_plan` et
      `pipeline_stage_skip_reason` (plan/skip recalculés à chaque étape) ; au plus une
      séquence active par œuvre (verrou `works.job_lock_seq` existant) ; stop/pause/resume
      sont proxifiés vers l'enfant (arrêt atomique du coordinateur d'abord) ; la reprise
      échoue le coordinateur et ses enfants et annule les workflows Temporal orphelins en
      **best-effort** ; `translate.temporal` est accepté comme enfant ordinaire. Les cartes
      d'étape affichent chaque enfant comme un job manuel, sans changement de `GET /jobs`,
      du détail d'œuvre ni du SSE. Aucune migration. Preuves :
      `tests/orchestration/test_pipeline_chain.py`, `tests/web/test_pipeline_api.py`,
      `tests/orchestration/test_manager.py` (115 tests ciblés, suite 2782 verte au lot).

- [x] **Plan de modèles équilibré (06/12/2026)** : voir le détail §9 — structure
      `main`/`judge`/`second_chance`, sélection manuelle, plan vide, tri-état de thinking,
      aperçu live, surcharges par rôle et éditeur avancé, Save vs Apply, persistance **v3**
      avec tolérance v1/v2, avertissements de famille (compromis du mode équilibré assumé
      sans avertissement). **Non déployé** (l'image live contient le
      plan v2, pas la structure équilibrée).

- [x] **QA déterministe multilingue (06/12/2026)** : les règles QA vivent dans les profils
      de langue (`QaProfile`, `LanguageProfile.gender_rules`) et le code générique n'a plus
      de branche `fr`/`en`/`zh`. `names` porte stopwords, longueur distinctive, synonymes et
      matching daté (décision/alias/entité visibles au chapitre) ; `numbers` porte tables de
      mots, unités, marqueurs ignorables et grammaire idéographique, avec **warning par
      défaut** (blocage opt-in par profil) ; `ratio` porte les bornes par paire et désactive
      les types non calibrés (`poem`, `author_note`) pour toute paire ; `gender_agreement`
      ne s'exécute que si le profil cible déclare marqueurs/pronoms/phrases nominales et
      exclusions. Langue inconnue (`other`) : comportement inerte/conservateur (noms
      génériques, nombres/genre inertes, ratio warning). `config/thresholds.json` ne bouge
      que la source/symbole des bornes (valeurs calibrées et digest inchangés). Preuves :
      `tests/qa/test_multilingual_qa_contract.py` (24 tests), suite 2818 verte au lot.

- [x] **Hygiène et statut du juge (06/12/2026)** : `QaIssue.is_defect` est un champ
      structurel du schéma v5 (strict : propriété requise, défaut vrai) ; une charge legacy
      sans champ vaut `true` et une entrée `false` est écartée à l'analyse. Une passe
      **vide** (confiance <= 0.0 et aucune issue réelle) devient `unavailable="empty"` : aucun
      vote, aucun score, exclue de l'agrégation et du désaccord, et un lot tout-vide lève
      `JudgeUnavailableError("empty")`. `derive_flag_severity` ne renvoie `blocking` que pour
      un contrôle déterministe bloquant en échec ; un flag **juge seul** (même `critical`),
      un warning, une faible confiance ou une indisponibilité restent `warning` — le juge
      reste consultatif (D-J30). `flag_severity` est exposé par les deux lectures
      (`list_segments`, `segment_view`) et l'UI affiche `blocking flag`/`warning flag` ;
      `translations.status` reste binaire. Une tentative `superseded` n'est **jamais**
      courante et ne fournit jamais de raison de flag ; un texte `stale` reste visible avec
      son statut mais sans flag courant. Aucune migration. Preuves :
      `tests/unit/test_judge.py`, `test_flag_reasons.py`, `tests/web/test_review.py`,
      `tests/integration/test_translation_pipeline.py`,
      `webui/tests/review-flag-reasons.test.tsx` (189 tests ciblés, suite 2807 verte au lot).

- [x] **Bible — occurrences, relecture, multi-modèles, filtres et qualité (06/12/2026)** :
      la politique `meaningful` route `keep`/`transliterate`/`hybrid` sur les types mappés
      (personnages, organisations, lieux) vers le conseil ; `translate` reste direct et les
      types non mappés restent `auto`. `POST .../bible/entities/{eid}/review` est un
      **aperçu de relecture sans écriture de décision** (rôle `reviewer` sinon `judge`,
      conseil, digest de la table de collisions dans la clé, candidat mécanique rendu pour
      une décision `nomenclature` non modifiée). `GET .../occurrences` renvoie des
      occurrences source datées (alias visibles au chapitre), ancrées
      (`excerpt[match_start:match_end] == form`) et bornées (`truncated`). Côté UI :
      synonymes **multi-modèles groupés** par backend/modèle (Usage = préremplissage seul,
      Save reste la seule écriture), panneau d'occurrences avec chargement incrémental,
      bouton éditeur « Re-evaluate this term » (advisoriel, sans écriture), filtres
      « Undecided only » / « Undefined gender only » persistés en URL. `GET
      /api/works/{id}/bible/quality` ajoute un audit **lecture seule** borné (alias inutilisé,
      occurrence hors plage, décision après premier usage, script cible étranger au profil,
      alias imbriqué, forme cible vide), sans auto-fix ; une cible `keep`/identité n'est pas
      signalée comme script étranger. Il ne remplace pas la langue : une cible latine
      anglaise dans une œuvre française n'est pas signalée. Preuves :
      `tests/unit/test_review.py`, `test_occurrences.py`, `test_bible_quality.py`,
      `tests/web/test_bible_review_occurrences.py`,
      `webui/tests/bible-multi-occurrences-review.test.tsx`,
      `bible-detail-filters.test.tsx`.

- [x] **Convention horaire par oeuvre (06/12/2026)** : reglage `times` de la politique de
      traduction (`auto` / `12h` / `24h`), resolu depuis le profil de langue cible pour
      `auto` (anglais en 12 h, autres cibles enregistrees en 24 h, repli 24 h). Regle
      universelle du prompt : une heure s'ecrit toujours en chiffres, jamais en toutes
      lettres ; le bloc est injecte au traducteur et au chemin de reparation, jamais au
            nommage ni au juge. Le reglage est local a l'oeuvre (non herite d'une serie) ;
      l'introduction du bloc change deliberement le `context_hash` de toute oeuvre
      (`CONTEXT_RENDER_VERSION` 6 -> 7, re-traduction assumee). Preuves :
 `tests/unit/test_translation_policy.py`,
      `tests/unit/test_measurement_policy.py`, `tests/web/test_translation_policy.py`,
      `webui/tests/work-page-translation-settings.test.tsx`. Verification sur `ai`
      (base `litellm` `2963ad5`) : tests cibles backend **80 passes** ; suite complete
      **2914 passes, 2 skips, 2 echecs preexistants** dans `test_inflight_completed.py`
      (`llm_call_id` absent de `EXPECTED_KEYS`), sans rapport avec cette unite ; ce
      correctif est depuis fusionne via `fix/inflight-completed-keys` (`df9c982` ;
      `7914247` inclut `llm_call_id` dans les cles du snapshot) ; `ruff` et `mypy` propres
      sur les modules touches ; webui **22 fichiers / 164 tests**, `i18n:check` et
      `tsc --noEmit` verts.

- [x] **Lots fusionnés du 06 au 08/12/2026 (HEAD `b701d59`)** : 130 commits et 32 fusions
      au-dessus de `8cea1ad`. Lots principaux, avec leur commit de fusion :
      `fix/repair-no-additions` `b701d59` et `fix/term-repair-enforcement` `c9baf07`
      (réparation contrainte, sans ajout ni omission) ; précision QA/audit
      `fix/qa-audit-precision` `98426e2`, `fix/detqa-more-precision` `a4e4e20`,
      `fix/number-nbsp-grouping` `4f67bb8`, `fix/qa-stale-superseded-rows` `5f4eea5`
      (verdicts `superseded` purgés) ; `fix/export-quote-conversion` `4262ef3`
      (guillemets après apostrophe d'élision) ; normalisation des résumés
      `fix/summary-quote-normalization` `0617fb9`,
      `fix/summary-anchor-regeneration` `99e22cd` et
      `fix/summaries-truncation` `83dff7b` ; pré-passe
      `fix/prepass-entities` `e46e5df` et `fix/delta-source-entity-guard` `1ade0ec` ;
      métadonnées `fix/metadata-title-repair` `c28f0a1` et `fix/metadata-title` `82e1b7d` ;
      preuves de flag `feat/flag-evidence-highlight` `104fcbe` et
      `fix/flag-evidence-backend` `44b8bd6` ; convention horaire `feat/work-time-format`
      `99882fc` ; plan de modèles `fix/model-plan-remove-independence-warning` `9d34bcd`.
      Autres fusions : `fix/delta-dedup-collisions` `452bd66`, `fix/audit-closed-loop`
      `f8a7eb4`, `fix/deterministic-qa` `00c36b3`, `fix/council-decisions` `001bf47`,
      `fix/audit-term-short-forms` `0edd899`, `fix/translate-retranslate-after-delta`
      `3fb2051`, `fix/export-download-safeguards` `4120cbc`, `fix/inflight-completed-keys`
      `df9c982`, `fix/names-short-alias-fp` `2963ad5`, `feat/live-llm-request-viewer`
      `f06ef1a`, `feat/review-flagged-filter` `7e8a876`, `fix/bible-synonym-use-feedback`
      `38fa889`, `docs/qa-bible-modelplan-sequence` `f83a7c8`, `fix/pipeline-goal-typing`
      `e042410`. Preuves : les suites citées par chaque lot ; aucune suite complète
      rejouée à `b701d59` dans cette réconciliation documentaire.

- [x] **Vérification du 06/12/2026** : suite backend **2886 passés, 2 skips, 5 warnings** ;
      `ruff` propre sur les fichiers modifiés et `mypy` **198 fichiers** ; webui **21
      fichiers / 145 tests**, `npm run build` et `npm run i18n:check` verts (1530 chaines,
      76 libelles, 128 sujets d'aide). Le flake SQLite connu
      `test_sequence_failure_stops_active_child` est apparu une fois sous charge puis a
      passé isolément et au rerun complet.

## 19. Livraisons de la session du 08/12/2026 (HEAD `0c7d5d3`)

Etat historique de la session : `litellm` à `0c7d5d3` ; `main` créée à `b701d59`
(branche de référence, `master` supprimée sans commit unique). Tous les lots ci-dessous
ont depuis été déployés avec `69ed523` (voir §20) ; à la date de cette section, l'image
live documentée restait `translation-factory:litellm-1f9265e`.

- [x] **Dépôt : `main` à `b701d59`, `master` supprimée** : `main` pointe sur `b701d59`
      (tête de `litellm` lors de la création, lot `fix/repair-no-additions`) ; `master`
      n'existe plus et ne portait aucun commit unique. Preuves : `git rev-parse main` =
      `b701d59`, `git branch --list master` vide.
- [x] **Réconciliation documentaire** (`da7f40c`) : `docs/CHECKLIST.md` et `docs/plan.md`
      remis à niveau sur `b701d59` (sections 18 et 19 de cette checklist) ; cette unité
      complète l'état à `0c7d5d3`. Preuves : `da7f40c`, `docs/CHECKLIST.md` §18.
- [x] **Bible / flags — investigation** (`a7799cf`) : le défaut d'affichage de la cellule
      QA était déjà corrigé à HEAD par `b881a20` (cellule séparée, libellé de portée) et
      `4de948b` (séparateur textuel) ; l'unité ajoute la régression test et le handover
      `docs/handover-bible-translation-flags.md` (sujet ouvert mais parqué : genre/names,
      complétude du segment, puces copie-safe hors scope). Preuves : `a7799cf`, `79186ce`,
      `2a76103`, `b881a20`, `4de948b`, `docs/handover-bible-translation-flags.md`.
- [x] **S12.2 — export de glossaire hérité** (`6c5ccd9`) : `translate-factory
      export-glossary` (JSON/CSV) et route API en **lecture seule** ; les entrées héritées
      portent `auteur="inherited"` et `origin_work_id`/`origin_ref_id` ; export déterministe
      sans impact sur les hashes. Preuves : `6c5ccd9`, `README.md` (`export-glossary`),
      `tests/unit/test_glossary_export.py`, `tests/web/test_review.py`.
- [x] **S12.3 — vue groupée de la bible de série** (`3bfc4ef`) : vue agrégée en lecture
      seule (œuvres, bible héritée, avancement) avec limite/offset, relations inverses
      « Followed by »/« Preceded by », refus des écritures (405) ; aucun changement de
      pipeline ni de hash. Preuves : `3bfc4ef`, `webui/src/pages/BibleSeries.tsx`,
      `tests/web/test_bible_series.py`, `webui/tests/bible-series.test.tsx`.
- [x] **V11 — EPUB TOC/JSONL** (`2f7b614`) : TOC hiérarchique (arcs -> chapitres), ancres
      stables, EPUB **octet pour octet** déterministe (mtime fixe, ZIP ordonné) et JSONL
      versionné (`translation-factory/export-jsonl/v1`) ; chapitres titre-seul exclus.
      Preuves : `2f7b614`, `docs/export-format.md` §« Schéma versionné »,
      `tests/integration/test_m5.py`, `tests/unit/test_export_jsonl.py`.
- [x] **V13 — sonde d'alignement en production** (`ee0e409`) : `probe
      alignment-coverage` en **lecture seule** (couverture source/cible, groupes
      merge/split, chapitres dégradés), sans impact sur `context_hash`/`translation_key`.
      Le câblage dans le pipeline de traduction reste un **blocage produit documenté**
      (décision D-CH1 : route texte libre rejetée). Preuves : `ee0e409`,
      `docs/decisions/2026-12-08-v13-aligner-production.md`.
- [x] **Métrique de changement de modèle** (`7498970`) : `effective_model_switches` par
      flux de rôle (traducteur + seconde chance partagés), `model_switch_by_phase` et
      événements persistés dans `jobs.result` ; distinct de `ModelDriftGuard`. Preuves :
      `7498970`, `src/factory/llm/model_switches.py`, `tests/unit/test_model_switches.py`.
- [x] **S12.1 — contexte série dans `extract`** (`f913b3f`) : prompt d'extraction **v6**
      dédié (les autres rôles restent en v5), résumé de l'œuvre précédente **lu à travers**
      (jamais copié), provenance `series_context`/`extract_prompt_fingerprint` au manifeste,
      dégradation visible (`absent`/`empty`) ; clés non-série inchangées. Preuves :
      `f913b3f`, `prompts/v6/extract.md`, `tests/unit/test_extract_series_context.py`,
      `tests/integration/test_prepass_pipeline.py`.
- [x] **Corpus série — ingestion et pré-passe** (`5b88ee4`) : 7 œuvres, 20 chapitres,
      1010 segments, chaîne `sequel` w002<-w001 ... w007<-w006 ; héritage matérialisé
      (entités/décisions/alias/facts/relations/règles d'adresse) sans re-décision, résumés
      lus à travers ; 128 appels / 0,134037 USD (plafond 150 / 8 USD non atteint) ;
      correctif de schéma pré-passe (`register_by_scene`). Preuves : `5b88ee4`,
      `scripts/series_corpus_ingest.py`, `.kilo/reports/series-corpus-ingest.md`.
- [x] **QE-1 — harnais de faisabilité** (`5287002`) : prototype évaluation-only, sans
      routage ; **MetricX-24-Hybrid-Large Apache-2.0** recommandé (reference-free),
      COMETKiwi rejeté (CC-BY-NC-SA-4.0) ; corrélation et rapport seulement. Le run
      neuronal n'est **pas exécuté** : blocage par le téléchargement du checkpoint
      (2,29 GiB) et l'absence de GPU (checkpoint section 10). Preuves : `5287002`,
      `eval/qe1/README.md`, `.kilo/reports/eval-qe1-feasibility.md` ; run neuronal exécuté
      depuis, voir §21.
- [x] **M6 — outillage inter-annotateurs / statistiques** (`02713d8`) : Cohen/Fleiss/
      Krippendorff, IC bootstrap, test des signes, permutation, d_z, rang-biserial, CLI
      d'accord et de scores MQM ; déterministe, sans LLM ni réseau. Preuves : `02713d8`,
      `docs/eval-interannotator.md`, `tests/eval/test_interannotator.py`.
- [x] **Mesure des contrôles de sortie** (`2cb05c8`) : `target_script` reste `blocking`
      (0 FP sur 1010 négatifs, 0 FN sur 934 positifs fabriqués) ; `target_language_id`
      mesuré à 1 FP sur 1010 négatifs et 0 FN sur 935 positifs fabriqués, et **recommandé**
      pour la promotion, sans changement de comportement dans ce lot. Preuves : `2cb05c8`,
      `src/factory/evaluation/target_controls.py`,
      `.kilo/reports/eval-target-script-promotion.md`.
- [x] **Promotion de `target_language_id`** (`7638ed4`) : `blocking` **seulement quand
      actif** (`generic_lingua_enabled=true`, `lingua` installé, langue supportée), sinon
      inerte `warning` ; désactivé par défaut ; une défaillance active route la réparation
      ciblée sur ses `segment_ids` (bornée à 2 rondes). Preuves : `7638ed4`,
      `docs/decisions/2026-12-08-target-language-id-blocking.md`,
      `tests/unit/test_generic.py`, `tests/unit/test_routing.py`.
- [x] **Revalidation du juge v9** (`3d75408`) : pré-enregistrement
      `docs/preregistration-judge-revalidation-v9.md` ; **INCONCLUSIF** selon la règle
      gelée (précision `major+` 0,098 < 0,10 à 0,002 près, IC95 0,043-0,210 ; rappel
      0,385 ; F1 0,156) ; 78/78 appels juge, 54/54 passes, 18/18 lots 3/3, 12/12 lignes QA
      3/3 ; 90 appels / 0,164568 USD ; aucun code, prompt ni seuil changé ; juge
      **consultatif** (D-J27/D-J30), J9/R1 ouverts. Preuves : `3d75408`,
      `docs/rapport-judge-revalidation-v9.md` §6, `.kilo/reports/judge-revalidation.md`.
- [x] **CostGuard v8.1** (`3c87885`) : plafonds **5 USD / arrêt 4 USD** appliqués, prix du
      **modèle servi**, budget durable dans `repair_manifest.json` (le cap ne peut être
      relâché) ; usage nul/négatif rejeté, tokens cachés non facturés deux fois. Preuves :
      `3c87885`, `.kilo/reports/costguard-v81.md`, `tests/unit/test_judge_v8.py`.
- [x] **Découpage EPUB de série** (`d1c1d4c`) : volumes déterministes de 3 chapitres
      (3/3/3/3/3/3/2) depuis l'échantillon de 20 chapitres ; chapitres copiés octet pour
      octet, hashes vérifiés, UUIDv5 reproductibles, ZIP déterministe. Preuves :
      `d1c1d4c`, `scripts/split_epub_series.py`, `scripts/README_epub_split.md`,
      `tests/unit/test_epub_split.py`.
- [x] **Traduction multi-arcs du corpus série** (`0c7d5d3`, `c642222`, `ddb8f49`) : run
      sur une **copie isolée** de la base, arrêté proprement au plafond de **300 appels**
      (`BudgetExceeded`, aucun 402) ; 9/20 chapitres et 476/1010 segments traduits, tous
      les 7 œuvres ont le chapitre 1 et w001 a les chapitres 1-3 complets ; 300 nouveaux
      appels / 0,266955 USD enregistrés, total base 428 appels / 0,400992 USD avec la
      pré-passe. Juge **consultatif** (247 appels), aucun repair déclenché par le juge et
      aucun changement de juge. Bloquants déterministes : `cjk_residual` w001, `numbers`
      w002/w007 ; warnings `names` (toutes les œuvres), `tu_vous` w004/w005 ; réparations
      ciblées 7/1/13. Audit **w001 seulement** (ronde 0 : 10 `term_variant` bloquants,
      ronde 1 interrompue par le plafond ; w002-w007 non audités). Runner et tests livrés :
      `scripts/series_translation_run.py`, `tests/unit/test_series_translation_runner.py`.
      Preuves : `0c7d5d3`, `c642222`, `ddb8f49`,
      `.kilo/reports/series-multiarc-translation.md`.
- [x] **Contexte série observé (run multi-arcs)** : contexte antérieur présent 6/6,
      `context_hash` concordant 7/7, absence de fuite 7/7 ; limite réelle : le résumé
      antérieur est tronqué par le budget de préfixe à 104-183 caractères pour 729-3047
      complets, donc le contexte est **faible** ; correction de budget proposée, prompts
      inchangés. Estimation : 600-700 appels pour les 20 chapitres sous le protocole juge
      renforcé. Preuve : `.kilo/reports/series-multiarc-translation.md` ; corrigé et
      re-mesuré en §21.

### 19.1 Blocages de la session

- [!] **Run neuronal QE-1 non exécuté** : le harnais et le rapport sont livrés, mais le
      run est bloqué par le téléchargement du checkpoint MetricX (2,29 GiB) et l'absence de
      GPU ; `ai` est joignable en fin de session (suite complète à `72683ab`, §20).
- [!] **Répertoires orphelins `.kilo/worktrees`** : le nettoyage reste en attente
      d'autorisation ; aucun répertoire n'a été supprimé.
- [!] **Traductions multi-arcs limitées par le budget** : le run s'arrête proprement au
      plafond de 300 appels (`BudgetExceeded`, aucun 402) après 9/20 chapitres et 476/1010
      segments ; w002-w007 ne sont pas audités et le contexte série reste faible (résumé
      antérieur tronqué à 104-183 caractères). Preuves : `0c7d5d3`, `c642222`, `ddb8f49`,
      `.kilo/reports/series-multiarc-translation.md`.

Statut au 08/12/2026 (session post-déploiement, §21) : QE-1 exécuté sur `ai`, répertoires
orphelins nettoyés, traduction série terminée (20 chapitres) avec le contexte corrigé.

## 20. Déploiement final et correction de régression (08/12/2026, HEAD `69ed523`)

Etat : `main` = `litellm` = `69ed523` (merge de `fix/epub-inline-tag-inventory`). Image
déployée `translation-factory:litellm-69ed523` (id
`sha256:3e850f1420898fb7b4da71099dca1f9614dff59e101904f1c2391f6366808b85`), qui remplace
l'image `litellm-72683ab` ; `tf-web` sain, HTTP 200 ; données intactes (8 œuvres,
41 chapitres, 2564 segments, 5349 traductions, 3805 appels LLM) ; `open-webui` et
`cloudflared` intacts. Points de rollback : `tf-web-prev-72683ab` et `tf-web-prev-b701d59`.
Les sauvegardes SQLite pré-déploiement ont été vérifiées `integrity_check=ok`.

- [x] **Suite complète distante à `72683ab`** : **3458 passés, 2 skips, 1 échec** ; `ruff`
      et `mypy` propres ; webui **201 tests** + build OK. L'échec local (flake/env) ne s'est
      pas reproduit sur `ai` ; l'unique échec distant est la régression réelle ci-dessous.
      Preuve : sortie de la suite complète sur `ai` à `72683ab`.
- [x] **Régression réelle identifiée et corrigée** :
      `test_inline_tag_regex_inventory_is_not_divergent` testait
      `factory.export.epub._INLINE_TAG_RE`, supprimé par V11 (`3bbbffc`) ; `epub.py` utilise
      désormais `_ALLOWED_TAGS` (vérifié : plus aucune occurrence de `_INLINE_TAG_RE` dans
      `epub.py`). Correction **test-only** sur `fix/epub-inline-tag-inventory` (`57962e1`,
      `d98282e`), fusionnée en `69ed523` : suite ciblée **106 tests passés** sur `ai` avant
      le rerun complet ; tests comportementaux ajoutés pour l'imbrication, l'adjacence,
      `br`, l'échappement `&`/`<` et les balises inconnues. Preuves : `57962e1`, `d98282e`,
      `69ed523`, `.kilo/reports/epub-inline-tag-inventory.md`.
- [x] **Suite complète distante à `69ed523` (après correction)** : `uv run pytest -q` ->
      **3470 passés, 2 skips, 5 warnings, 0 échec/erreur** en 163,09 s ;
      `uv run ruff check src tests` -> all checks passed ; `uv run mypy` -> success, no
      issues in **209 source files**. Le test auparavant en échec
      `test_inline_tag_regex_inventory_is_not_divergent` **passe**. Preuve : sortie de la
      suite complète sur `ai` à `69ed523`.

## 21. Session post-déploiement (08/12/2026, HEAD `dd59fa6`)

Etat : `main` = `litellm` = `dd59fa6` (merge de `feat/series-multiarc-final`). Image
déployée `translation-factory:litellm-6476e82` (id
`sha256:4bee3c938f2b37bde8cfed1b30a1f85db13b48b92305f3322c34f1843a3d3cb1`), qui remplace
`litellm-69ed523` ; `tf-web` sain, HTTP 200 ; point de rollback `tf-web-prev-69ed523` ;
sauvegarde pré-déploiement `integrity_check=ok` ; `open-webui` et `cloudflared` intacts.
Cette section ne crée ni plan ni décision : elle enregistre l'état et les preuves.

- [x] **QE-1 — run neuronal exécuté sur `ai`** : MetricX-24-Hybrid-Large v2p6 en bfloat16
      (Apache-2.0), GPU gfx1100 (W7900), torch 2.9.1+rocm6.4 ; 60 segments / 26 fenêtres,
      10 s, pic VRAM 2,54 Go. Corrélations : `judge_any` Spearman **0,307** (IC95
      0,110-0,501, p=0,020), AUC **0,693** ; `det_nonname_any` rho **0,084** (p=0,548),
      AUC **0,555**. Gate **atteint** -> `triage_candidate` ; base inchangée, aucun
      changement de production, de juge ni de prompt. Preuve :
      `.kilo/reports/qe1-metricx-run.md` (gitignoré).
- [x] **Défaut de résumé antérieur corrigé** (`6476e82`) : `PRIOR_MIN_CHARS = 1000` et
      `truncate_head(..., min_chars=...)` ; ordre de dégradation inchangé
      style -> noyau -> œuvre -> antérieur ; dépassement borné documenté. Hashes non-série
      et préquelle inchangés ; re-invalidation série documentée (le texte antérieur retenu
      change -> nouveau `context_hash`/`scene_hash`). Décision :
      `docs/decisions/2026-12-08-prior-summary-minimum.md`. Preuves : `caff891`,
      `dd4c348`, `6476e82`, `tests/unit/test_prefix_budget.py`,
      `tests/unit/test_series_inheritance.py`.
- [x] **Image `litellm-6476e82` déployée** : id
      `sha256:4bee3c938f2b37bde8cfed1b30a1f85db13b48b92305f3322c34f1843a3d3cb1` ; `tf-web`
      sain, HTTP 200 ; rollback `tf-web-prev-69ed523` ; sauvegarde base
      `integrity_check=ok` ; `open-webui` et `cloudflared` intacts.
- [x] **Suite complète sur `ai` à `6476e82`** : **3483 passés, 2 skips, 0 échec** en
      132,48 s ; `ruff` et `mypy` propres. À `69ed523` : 3470 passés, 2 skips, 0 échec
      (§20). Preuve : sortie de la suite complète sur `ai`.
- [x] **Re-run de traduction série avec le contexte corrigé** (branche
      `feat/series-multiarc-final`, fusionnée en `dd59fa6`) : plafond de **500 appels**
      atteint proprement (aucun 402) ; w002-w004 entièrement re-traduits, w005/w006
      chapitre 1, w007 non finalisé à ce stade ; **11/17 chapitres, 499 nouveaux segments** ;
      **500 appels / 0,309364 USD** enregistrés (0,655777 USD estimés) ; résumé antérieur
      désormais à 1000 caractères (w007 729/729), **5/6 `context_hash` concordants**
      (w007 périmé par le plafond), **6/6 sans fuite** ; audits w002/w003 `no_progress`,
      w004 interrompu, w005-w007 non audités. Correctif cache-artefact du runner
      (`289bc32`) et tests (`dd59fa6`). Preuves : `289bc32`, `dd59fa6`,
      `.kilo/reports/series-multiarc-translation.md`.
- [x] **Continuation terminée — corpus série entièrement traduit** : les 6 chapitres
      restants sont finalisés (w005 14-15, w006 17-18, w007 19-20), portant w005 à
      13-15, w006 à 16-18 et w007 à 19-20 ; la base n'a pas de w007 ch21. Run sur copie
      isolée (`--only-chapters 14,15,17,18,19,20`, `--max-calls 600 --max-usd 30`,
      `audit_max_rounds=2`, seconde chance désactivée) : **383/383 segments acceptés ou
      flaggés**, **460 appels / 0,278638 USD** enregistrés (0,542889 USD estimés), plafonds
      non atteints (`stopped=None`) ; cumul base **1388 appels / 0,988994 USD** enregistrés.
      Blocs antérieurs : w005 1000/2465, w006 1000/3047, w007 729/729 ; hash match
      **3/3** en preuve et **8/8** en appartenance par chapitre, **0 fuite**. Audits
      2 rondes : w005 `no_progress` 2 bloquants restants, w006 `max_rounds` 1 restant,
      w007 `no_progress` 5 restants ; déterministes : w005 warnings, w006 aucun, w007
      `numbers` bloquant 1 + `gender` warning ; juge consultatif seulement. Les lignes
      périmées de w007 ch19 sont marquées `superseded` puis re-finalisées à de nouveaux
      hashes (`e8ce...`/`f004...`, 38 lignes) ; ch20 est neuf (`b11f...`/`9a51...`).
      Aucun changement de code ni commit dans la continuation. Preuve :
      `.kilo/reports/series-multiarc-complete.md`.
- [x] **Corpus série complet avec le contexte corrigé** : 20 chapitres traduits ; w001 a
      été traduit avant le correctif mais n'a pas de bloc antérieur (prequel), donc son
      contexte reste inchangé.
- [!] **Observation dual-hash (6 chapitres)** : six chapitres portent un second hash
      stocké sur des segments non réparés par l'audit (phase delta vs phase audit après
      décisions de nommage). Le recalcul concorde avec le hash de phase audit courant ;
      même motif qu'au run partiel w002-w004 : ordre de pipeline attendu, pas le
      correctif de résumé ; un futur run idempotent re-traduirait ces segments non
      réparés.
- [x] **Nettoyage des répertoires orphelins `.kilo/worktrees`** : 8 répertoires non
      enregistrés supprimés (~3,1 Go), plus 2 après la fin des sessions actives ; seul le
      worktree de continuation actif reste. Aucun `git worktree prune`, aucune suppression
      de branche dans cette tâche. Preuve : sortie de la commande de nettoyage.
- [!] **Blocages maintenus** : unités systemd de sauvegarde exclues par l'opérateur (pas de
      sudo + unités orientées PostgreSQL incompatibles avec SQLite ; sauvegarde SQLite
      utilisateur déjà installée, cron `15 3 * * *`, rétention 14 jours, `integrity_check=ok`,
      §0/§10) ; audits série bornés par `audit_max_rounds=2` avec findings bloquants
      rapportés (w005 2, w006 1, w007 5) ; flags juge élevés (w005 12 majeurs / 14
      mineurs) ; QE-1 terminé ; répertoires orphelins nettoyés.

