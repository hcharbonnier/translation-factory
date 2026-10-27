# Checklist d'avancement — état consolidé au 27/10/2026

Checklist **unique** du projet : elle remplace et absorbe `CHECKLIST.md` (journal
M0–M7/W1–W8), `CHECKLIST-sota.md` et `CHECKLIST-multilingue.md` (fondus le 22/10).
Le détail des décisions, correctifs et contradictions est dans `docs/rapport.md` ;
cette page ne porte que l'**état**.

Convention : `- [x]` fait · `- [ ]` à faire · `- [!]` alerte. Preuve = code + test
présents (vérifiés le 27/10). Compteur de non-régression faisant foi :
**1289 tests verts** (1 skip) · `mypy --strict` · `ruff` — 27/10
(le handover N7 annonçait 1217 : l'état réel du commit `98c6b0e` était
1219, vérifié au rejeu ; build webui + `i18n:check` : verts rejoués le
27/10 avec N6 — 905 chaînes, parité en/fr ; N6 committé en `2892d62`
après le handover « non committé » — toujours re-vérifier l'état git et
le compteur au rejeu ; 1231 re-vérifié le 27/10 à la tranche N8/N9,
docs seules ; 1239 = 1231 + 8 tests des tranches lot B-2/B-6 + revue ;
1259 = 1239 + 20 tests des tranches arbitrage §6.1 + B-1 + B-3, exécutée
complète le 27/10 en 8 min 37 ; 1271 = 1259 + 12 tests de la tranche B-4
(8 `test_judge` + 1 `test_judge_guard` + 3 `test_judge_prompt_v5`),
exécutée complète le 27/10 en 8 min 30 — tranche §6.1+B-1+B-3 trouvée
**committée** en `e2cb722` au rejeu malgré le handover « non committé »,
piège méthodologique confirmé ; 1285 = 1271 + 14 tests de la tranche B-5,
exécutée complète le 27/10 en 8 min 41 ; 1289 = 1285 + 4 tests de la revue
locale B-4/B-5 (escalade de sévérité minoritaire arbitrée, délimiteurs vs
source, rhétorique/anaphores), exécutée complète le 27/10 en 8 min 24).

## 0. Transversal (permanent)

- [x] Non-régression : 1289 tests verts (1 skip), mypy strict, ruff — 27/10
- [x] Logs du backend sur la console (stdout) des conteneurs : `configure_logging`
      (`factory/logging.py`, niveau `FACTORY_LOG_LEVEL`), `PYTHONUNBUFFERED=1`,
      uvicorn sans configuration propre (`log_config=None`) — 23/10
- [x] Invariants 1–9 tenus : clés d'idempotence sur IDs/versions (`translation_key`,
      `repair_key`, `judge_key`, `scene_key`, `_map_key`, `_inputs_digest`,
      `_context_hashes`), bible append-only versionnée, `llm_calls` complets (erreurs,
      annulations, troncatures), séparation juge/traducteur, invalidation par hash —
      vérifié 22/10
- [x] Règle multilingue : aucune règle linguistique codée en dur hors
      `factory/languages.py` — **arbitrage** : libellés d'export `_CHAPTER_LABEL`/
      `_GLOSSARY_LABEL` (`export/epub.py`) = catalogue d'export, exemption assumée
- [ ] Sauvegarde `pg_dump` planifiée + test de restauration

## 1. Socle pipeline — terminé (M0–M5, 15–16/10)

- [x] **M0 Ingestion / IR** : migrations `works/arcs/chapters/segments`, parser TXT+EPUB
      (durcissement spine/TOC, balisage inline équilibré), normalizer (NFC, OpenCC,
      pleine largeur), cleaner, segmenter (IDs stables `w{œuvre}.c{chap}.p{i}`),
      arcs 50–100 ch. sur frontières naturelles, rapport d'anomalies, arrêt sur trou —
      15/10 · critère « 3 œuvres ingérées sans perte » — 15/10
- [x] **Multilingue ingestion** : encodage déterministe (`ingestion/encoding.py`),
      replis « jamais 0 chapitre » (TXT et EPUB), préambule conservé,
      `--chapter-regex`, codes de langue locaux (`en_US` → `en`), détection par script
      dominant, volumes (`volume_rules`, `volume_starts`), assistant LLM de règle
      (`ingestion/chapter_rules.py` + `suggest.py`, grammaire autorisée, rejets typés,
      jamais de règle fraîche sans humain) — 19–21/10 (`plan-ingestion-txt.md`)
- [x] **M1 Pré-passe / bible** : map-reduce extraction (parallèle, Batch API optionnel),
      réduction + validations LLM bornées, nomenclature par fréquence, guide de style,
      résumés arc/œuvre (pliés, bornés, réparés), relecture `reviewer` + conseil
      **loté** (15/désaccord, thinking coupé), gel `runs` versionné ; rôles `summarizer` ;
      `LlmTruncatedError` + réparation des sorties inexploitables ; repli sans trace de
      raisonnement — 15/10, durcissements 19–21/10
- [x] **M2 Traduction / QA** : alias index Aho-Corasick, assemblage de contexte
      (préfixe stable, `context_hash`), analyse de scène, traduction segmentée,
      QA déterministe (alignement, balisage, résiduel, ratio, noms, boucles, ponctuation,
      tu/vous), juge MQM (famille ≠ traducteur), routage accepted/flagged, réparation
      ciblée (max 2), `llm_calls` complets, banc d'essai interne — 15/10
- [x] **M5 Export** : typographie par profil (fr complet, identité ailleurs), EPUB
      reconstruit (métadonnées, TOC, balisage préservé), glossaire optionnel, JSONL
      bilingue, idempotence testée — 16/10
- [ ] Critères dépendant d'un corpus réel → §9 (pilote 100 ch., run 500+ ch.)

## 2. Multilingue — terminé (16/10, ja 19/10)

- [x] Socle `languages.py` : profils `zh-s`/`zh-t`/`ja`/`fr`/`en` + repli `other`,
      `normalize_language_code`, `detect_source_language` (script dominant) ; migrations
      `0004` (renommages `canonical_form`/`alias_form`/`target_form`,
      `source_language`/`target_language`, backfill `fr`) — 16/10
- [x] Nomenclature **identité** hors zh (pinyin/hépburn conditionnels), politesse en
      texte libre, typographie et résiduel par profil, ratios par paire (`RATIO_BOUNDS`,
      repli 0,5–3,0), prompts génériques source→cible (placeholders, jamais de pivot) —
      16/10
- [x] Extension **japonais** (hepburn, détection kana, revue des lectures) ; titres de
      chapitre et volumes par profil (`ChapterRule`, `volume_rules`) — 16–19/10
- [ ] (opérateur) fumée E2E non-chinoise EN→FR puis FR→EN → §9
- [ ] (opérateur) attestation R1 : cohérence des données post-migration `0004` sur
      PostgreSQL → §9

## 3. Corrections SOTA C1–C2 — terminé (18/10)

- [x] **C1 (P0)** : C1.1 résolution d'alias/fusion d'entités (variants + validation LLM,
      plafond 100) · C1.2 résumés d'arc/œuvre · C1.3 coûts réels + budget (prix par
      modèle, paliers 90/100 %) · C1.4 journalisation des échecs LLM · C1.5 contrôle
      mécanique des termes flexionné · C1.6 matrice d'appel automatique (`address_forms`
      dans `prompts/v3|v4/extract.json` — **pas v2**) — 18/10
- [x] **C2 (P1)** : C2.1 juge MQM multi-passes (majorité/médiane, mode renforcé) +
      outil de calibration (`factory calibrate`, κ de Cohen) · C2.2 routage adaptatif
      (escalade d'effort, réparation pilotée par signalement) · C2.3 détection
      d'omission (médiane de fenêtre, par profil) · C2.4 bench stratifié (quotas,
      fenêtres contiguës assumées) + piège de contamination (pseudonymes, témoin) — 18/10
- [x] Correctifs mineurs : faits par variante compacte, arcs sur frontières naturelles,
      symétrie batch/sync tool-calling, `_freeze` append-only, langue de sortie déclarée
      dans les prompts, `llm_calls.bible_version` — 18/10
- [ ] (opérateur) mesure d'accord juge/humain → §9

## 4. SOTA avancé C3 — à faire

- [ ] C3.1 Refine source-ancré (`translation/refine.py`, fenêtres à enjeu, sortie
      structurée versionnée)
- [ ] C3.2 Exemplaires de style (2–4 paires source→cible, bloc 4bis, hors `context_hash`)
- [ ] C3.3 Métriques littéraires : littéralité/diversité, QA-based (corrélation humaine
      à mesurer), BWS/ESA, seuil de péremption « dérive stylistique »
- [ ] C3.4 Enrichissement fin d'arc des fiches (`character_facts`, append-only +
      `invalidate_stale`)
- [ ] QE de triage (cascade qualité/effort) — différé, en amont de C3.1
- [x] B5 résiduel : revue de nomenclature au-delà de `TOP_N=200` et résolution (pas seul
      signalement) des collisions résiduelles — **livré par la section 4bis (N3)**,
      27/10 : plafond supprimé (borne de coût `review_max_decisions`), collisions
      tranchées par le conseil, résiduelles = identités délibérées justifiées · preuve :
      `tests/unit/test_review.py`

## 4bis. Nommage des entités — en cours, `N1`…`N8` livrés 27/10 (`N9` = bascule `prompts/v5` avec `N2`)
(`docs/plan-nommage-entites.md`)

Problème : sur source latine (ex. en→fr), 100 % des décisions v1 sont un repli
« identité » persisté comme terminologie obligatoire ; revue limitée au top 200.

- [x] **N1 — plus de non-décision persistée** : `decide()` hors zh/ja retourne
      `target_form=None` ; `persist_decisions` ne persiste que les propositions
      tranchées (`decided_decisions` filtre et la revue ne reçoit plus d’entité
      identité implicite) — 27/10 · preuve : `tests/unit/test_nomenclature.py`
- [x] **N2 — rôle `namer`** (optionnel, repli `analyst` via `REQUIRED_ROLES`),
      `prepass/naming.py` (lots de 30, validation mécanique : ID inconnu,
      collision intra-lot/avec formes déjà tranchées, forme vide ; entité
      absente de la réponse laissée **non décidée**), schémas
      `NamingDecision`/`NamingBatch`, `prompts/v5/namer.md` (bascule unique
      `prompts_version` v4 → v5, copie de `v4/` à l'identique), carte-guide
      (locales en/fr), chaînage pré-passe (après le guide de style, avant la
      revue), persistance `auteur="namer"` idempotente par entité, extraits
      d'occurrence par Aho-Corasick — 27/10 · preuve :
      `tests/unit/test_naming.py`, `tests/integration/test_prepass_pipeline.py`
      (`test_prepass_naming_for_identity_profiles`)
- [x] **N3 — revue à couverture complète** : `TOP_N` supprimé (tri
      déterministe `(-fréquence, forme)`, borne de coût optionnelle
      `review_max_decisions`, défaut illimité, affichée dans la progression) ;
      payload relecteur enrichi (`strategie`, `confidence`, `mechanical_form`,
      justification du namer conservée) — l'empreinte en dépend (invariant 6) ;
      critères explicites dans `_judge_system_prompt` (keep sur type commun à
      confirmer via `confirm_keep`, cohérence des composées, collisions, forme
      courte, forme mécanique, note Hepburn) ; routage par risque `needs_council`
      (désaccord, keep non confirmé sur {faction, technique, item, titre, lieu},
      confiance < `naming_confidence_threshold` (0.6, fixé avant mesure),
      collision) même si le relecteur est d'accord ; le conseil reçoit les
      collisions comme points à trancher (motifs + formes concurrentes en
      payload) et les **résout** ; `remaining_collisions` = identités que le
      conseil laisse volontairement identiques (justifiées) ; décision `human`
      ou `inherited` jamais relue (pipeline : exclusion élargie) ; point routé
      sans décision du conseil reste en l'état (jamais de forme vide) — 27/10 ·
      preuve : `tests/unit/test_review.py`, `tests/integration/test_prepass_pipeline.py`
      (`test_prepass_never_retranches_human_or_inherited`)
- [x] **N4 — cohérence des entités composées** : `prepass/composition.py`
      (pur, sans LLM) — `find_composites` réutilise `AliasIndex`
      (Aho-Corasick, invariant 3) sur la table d'alias du périmètre relu,
      frontières de mots du profil **source** via `term_rules` (CJK :
      sous-chaîne, latin : « Han » hors de « Hannah »), liens dédupliqués
      triés `(entity_long, entity_short, alias_long, alias_short)` ;
      `check_composite_consistency` compare en espace normalisé
      (`qa.term_check` : `INFLECTABLE` avec flexions puis repli `PREFERRED`
      fold, frontières du profil cible : « Art » happé dans « partage »
      refusé), un côté non décidé n'est pas comparable ; injection **par ID**
      de la section « Incohérences d'entités composées » au relecteur
      (avant « Décisions à relire », uniquement si le lot est concerné) —
      son empreinte `_composite_digest` (version
      `COMPOSITE_INPUT_VERSION`) entre dans la clé du lot (invariant 6 : la
      table d'alias ne fait pas partie de l'empreinte des décisions) ;
      motif (v) « incohérence d'entité composée » dans `needs_council` sur
      l'**entité englobante**, même d'accord (verdict neutre synthétisé si
      le relecteur omet la décision) ; le conseil reçoit `composite_with`
      (composante : ID, canonique, forme cible, alias impliqués) ; jamais
      de réécriture automatique : non tranché → `remaining_composite_issues`
      (porté au bilan `PrepassResult.composite_issue_count`, jobs et CLI) ;
      `qa/deterministic.py` non modifié (contrôle amont sur la bible) ·
      écarts assumés : routage de la seule englobante (la composante garde
      ses propres verdicts), comparaison au périmètre relu (cible
      human/inherited non re-tranchée ⇒ aucune comparaison) — 27/10 ·
      preuve : `tests/unit/test_composition.py`,
      `tests/unit/test_review.py` (injection, routage, résolution, résiduel,
      cohérent non routé, empreinte)
- [x] **N7 — commande `rename-entities`** (migration des bibles « identité »
      pré-N1) : `bible/rename.py` — sélection des replis
      `auteur="nomenclature"`, stratégie « identité » **courants**
      (`load_bible` ne relit que la dernière version : human/inherited/namer/
      council plus récents exclus, jamais re-tranchés, D-N8) ;
      `rename_preview` simule la bible **sans** les décisions du périmètre
      avec pré-bump de version (même mécanique que `edit._with_decision`) —
      borne **haute** de chapitres/segments `stale`, sans écriture, avant
      confirmation CLI (`--yes`) ; `naming.rename_entities` re-tranche le
      périmètre **fixé** (mêmes lots/payload/validation que la pré-passe,
      v+1 append-only par entité, `_persist_rename_decisions` ; l'en-tête
      « décisions déjà arrêtées » n'annonce que les formes hors périmètre —
      la justification identité n'est jamais présentée au namer, D-N5 ;
      namer muet/collision → le repli reste et l'entité est re-sélectionnée) ;
      revue ciblée N3 sur **ces entités seules** (relecteur → conseil,
      routage par risque inchangé, corrections v+1 append-only) ;
      `invalidate_stale` après écriture sur la bible rechargée (invariant 6) ;
      bilan `RenameResult` (selected/renamed/not_renamed/corrections/
      résiduel/stale + bible_version + dégradations visibles — prompt
      `namer.md` absent : rien n'est écrit) · câblage : job `rename`
      (`orchestration/stages.py` `run_rename_stage`, `REGISTRY` ;
      `STAGE_CONFLICTS` étendu — conflits comme la pré-passe, audit restant
      compatible lecture seule ; `guards.LLM_STAGES`) ; CLI
      `rename-entities <work_id> [--yes] [--no-invalidate]` (aperçu puis
      confirmation avant le job) ; webui `GET /works/{id}/bible/rename-preview`
      (`RenamePreviewOut`, lecteur, sans CSRF — lecture seule ; le bouton +
      clé d'i18n arrivent avec N6) ; aucune migration (rien n'est persisté de
      plus) · écarts assumés : l'aperçu est une borne haute (les formes cibles
      sont inconnues avant le namer ; l'invalidation réelle reste exacte) ;
      `frequency` reconstruite = alias le plus fréquent (proxy observable,
      tri des lots seulement) ; collisions/composées évaluées dans le
      périmètre relu (couverture complète au prochain run de pré-passe) ;
      crash entre namer et revue : le re-jeu saute l'entité déjà re-tranchée
      (idempotence, spécification §N7) — 27/10 · preuve :
      `tests/unit/test_rename.py` (13 : sélection, aperçu borne haute,
      v1+v2+v3 append-only, idempotence, jamais re-tranché, collision,
      en-tête anti-acquiescence, dégradation sans `namer.md`, invalidation,
      `--no-invalidate`, verrous de job), `tests/web/test_bible.py`
      (`test_bible_rename_preview_endpoint`),
      `tests/orchestration/test_cli_jobs.py`
      (`test_cli_rename_entities_refuses_unknown_work`)
- [x] **N6 — webui du nommage** (écran Bible + écran Modèles) : colonnes
      **stratégie** et **confiance** (tri par clic, croissant d'abord — les
      propositions les moins sûres en tête, confiances inconnues en fin),
      filtre par décision (« non décidées » / « stratégie : keep » / auteur
      namer·council·human·inherited·nomenclature), indicateur d'en-tête
      « N entités non décidées » (sous le résumé de bible, tous onglets) ;
      actions en masse de l'onglet entités : « Appliquer les formes
      proposées » — ratification en masse des décisions namer courantes,
      v+1 `auteur="human"` formes inchangées, confiance `NULL` (N5), verrou
      optimiste **par entité** sur le snapshot, invalidation via
      `bible/edit.py` (`apply_proposals` → `_apply_edit`), audit
      `bible.proposals_apply` (`GET /works/{id}/bible/proposals` aperçu
      lecteur sans écriture + `POST .../proposals/apply` éditeur) ; «
      Relancer le nommage sur les non décidées » — job `rename` périmètre
      `undecided` : `undecided_selection` (entités sans décision courante,
      `load_bible` fait foi — human/inherited jamais entrants, D-N8),
      même chaîne N7 (namer v1 → revue ciblée → `invalidate_stale`),
      idempotent (l'entité nommée sort du périmètre au re-jeu) ;
      paramétrage bout en bout (`?scope=undecided` sur `rename-preview`,
      `params.scope` du job, CLI `rename-entities --scope identity|undecided`,
      refus explicite d'un périmètre inconnu — stage et preview) ; bouton
      « Re-trancher les replis identité » (N7 branché : aperçu GET puis job,
      reprise de conflits comme la fiche œuvre — arrêt et reprise / arrêt
      coopératif des jobs CLI sans relance) ; rôle `namer` à l'écran
      Modèles : carte-guide `models.guide.namer.*` (inter-familles
      relecteur/conseil, repli analyste) et badge « optionnel — repli sur
      analyste » au lieu de l'alerte (`RoleAssignmentOut.fallback`) ;
      `stage.rename` labellisé (dialogues de conflits + historique complet
      de la fiche œuvre) ; i18n `bible.naming.*`, `bible.undecided.*`,
      `bible.filter.decision.*`, `models.roles.optional_fallback`,
      sujet d'aide `bible.naming` (en/fr) — 27/10 · écarts assumés : la
      ratification porte sur **toutes** les propositions namer courantes
      (pas de sélection à la souris ; la ratification unitaire reste par
      l'éditeur d'entité, D-N8) ; les clés du guide suivent la convention
      livrée `models.guide.<role>.*` (la spec pré-migration disait
      `models.role.namer.*`) ; aperçu `undecided` simulé par décision
      placeholder (forme canonique) — exact sur le rendu (« (non décidé) »
      disparaît, ref `v: 0 → 1`), borne haute pour les empreintes déjà
      périmées · preuve : `tests/unit/test_rename.py` (+7 : sélection non
      décidées, simulation placeholder v1, aperçu sans écriture, run v1+revue
      correction+invalidation, idempotence second run muet, périmètre inconnu
      refusé par le stage), `tests/web/test_bible.py` (+4 :
      `?scope=undecided` + périmètre par défaut intact, propositions
      preview→apply v1→v2 human confiance `NULL` + audit + impact, verrou des
      versions prévisualisées, refus 409 pendant un job de nommage actif),
      `tests/orchestration/test_cli_jobs.py` (+1 : `--scope` inconnu refuse
      sans job), `tests/web/test_llm_config.py` (fallback namer → analyst,
      autres `null`) ; build webui + `i18n:check` verts (905 chaînes en/fr) ;
      **durcissement post-revue** : verrou optimiste ancré sur l'aperçu
      (`expected_versions` renvoyées par le client — une proposition apparue
      ou changée depuis est `skipped`, jamais ratifiée à l'insu du
      relecteur ; carte vide `{}` = rien à ratifier, testé) + refus 409 de
      l'apply tant qu'un job écrivant des décisions namer est actif
      (pré-passe/re-nommage/pipeline — le pipeline enchaîne la pré-passe ;
      testé) — la fenêtre de course du correcteur du conseil est fermée par
      la sérialisation des jobs, pas par un verrou de ligne (review.py
      inchangé)
- [x] **N5 colonne `term_decisions.confidence`** (migration `0020`, nullable,
      sans backfill) : la confiance déclarée du namer vit en colonne —
      `_decision_row` n'écrit plus le marqueur « Confiance : … » (la
      justification redevient le raisonnement seul ; l'empreinte
      `_decisions_digest` change, la relecture rejoue une fois, voie normale
      d'invalidation) ; écrite par le namer et copiée à l'héritage
      (`inherit._copy_decisions`), `NULL` pour mécanique/conseil/humain ;
      reprise : `stored_naming_decisions` lit la colonne d'abord, le parse
      `_confidence_from_justification` reste le repli des lignes d'avant 0020
      (jamais de re-tranchement) ; exposée dans `Bible.TermDecision` et
      `web/schemas.DecisionVersionOut`, dans le diff de versions
      (`DIFF_FIELDS`) — 27/10 · preuve : `tests/unit/test_naming.py`
      (`test_stored_naming_decisions_read_column_first`,
      `test_stored_naming_decisions_legacy_marker_bridge`),
      `tests/unit/test_nomenclature.py`, `tests/unit/test_bible_families_persist.py`,
      `tests/unit/test_series_inheritance.py`, `tests/web/test_bible.py`
- [x] **N8/N9 docs** : `architecture.md` §6 — bloc « Règles de nomenclature par
      défaut » remplacé par les **trois niveaux** (mécanique / éditorial /
      contrôle) avec le `namer`, la règle « décision tranchée seulement »,
      `keep` = choix tracé, relecture à couverture complète + routage par
      risque, job `rename` ; lignes `term_decisions` du modèle de données
      mises à jour (stratégie `keep`, confiance, auteurs) ;
      `docs/rapport.md` — D-N1…D-N9 actés dans les acquis (point 10) et
      acquis 5 réaligné sur la migration LiteLLM (D-M9 : garde-fou inter-familles
      porté par l'admin, plus par `family_conflicts`) ;
      `AGENTS.md` — invariant 2 complété (« une décision n'existe que si elle
      a été tranchée ; la conservation est un choix tracé »), table des rôles
      LLM (10 rôles, replis, gardes inter-familles), statuts des plans
      rafraîchis ; `docs/plan-migration-litellm.md` annexe 2 — carte-guide
      `namer` (alignée sur les clés `models.guide.namer.*` livrées en N6) ;
      la bascule `prompts_version = "v5"` est **faite** avec N2 (copie `v4/` +
      `namer.md`, `test_prompt_formatting.py` couvre `namer`, invalidation
      attendue des clés d'idempotence, invariant 6) — 27/10 · tranche docs
      seules, compteur inchangé
- [ ] Évaluation : jeu annoté multi-paires, œuvre peu diffusée, ablation (a)→(d),
      seuils fixés avant mesure

## 4ter. Qualité du pipeline (audit aval) — en cours, première tranche 27/10 (`docs/plan-qualite-pipeline.md`)

Audit en quatre volets (traduction, QA/juge, pré-passe/contexte, aval) hors nommage ;
constats marqués ✔ revérifiés directement dans le code. Ordre : A → B → E → C → D → F → G
(le plan nommage s'intercale avant D).

- [x] **A-1/A-2/A-3/A-4/A-5/D-1/F-3 — première tranche** :
      `context_hash` couvre alias, noyau et textes de résumés ; `core_limit` câblé ;
      alignement validé à la source (doublons/IDs inventés filtrés, rappel ciblé
      des manquants) ; couture Temporal du dernier lot + cascade bornée ; budget
      `seam-*` agrégé, `BudgetExceeded` non retryable ; seconde chance compare le
      statut publié et exige une marge de score ; anti-spoiler à date ; type de
      segment rendu `[id|type]` ; `CONTEXT_RENDER_VERSION=3` — 27/10 · preuve :
      `tests/unit/test_context_hash_coverage.py`, `test_alias_anti_spoiler.py`,
      `test_probes.py`, `test_translation_pipeline.py`, `test_book_workflow.py`
- [x] **A-6 — seconde chance** : compare le statut publié, exige une marge de
      score (`second_chance_min_gain`) et transmet explicitement
      `reasoning_effort` à `repair_window` — 27/10
- [ ] **A-6 reste** : calibrer la marge en contexte réel (mesure A/B)
- [x] **A-7 — hygiène** : `extract.md:1` « v3 » → « v4 », docstring
      `models/prepass.py:5` (référence `prompts/v4/`), paramètre `zh` de
      `_validate_type` renommé `source`, tie-break `(attempt, id)` dans
      `epub.py`/`arc_audit.py` (aligné sur `pipeline.py`) — 27/10 · preuve :
      `tests/integration/test_m5.py`, `tests/unit/test_arc_audit.py`,
      `tests/integration/test_m4.py`
- [x] **A-8 — dégradations silencieuses rendues visibles dans le bilan** du job :
      paires de variantes non examinées (plafond), formes extraites
      introuvables dans le texte, profils de langue servis par le repli
      `other`, couture sautée (œuvre à arc unique) — 27/10 · preuve :
      `tests/unit/test_degradations.py`, `PrepassResult`/`TranslationResult`
      (`seam_skipped`, `profile_fallbacks`, `variant_pairs_dropped`,
      `unfound_forms`) portés dans `jobs.result` par `stages.py`
- [x] **B-9 `check_tu_vous`** : par segment, attribution par l’analyse de scène,
      règles à date, `segment_ids` renseignés, marqueurs `_FR_TU_RE` sans
      faux positif sur `ton`/`te` nom commun — 27/10 · preuve :
      `tests/unit/test_tu_vous_cases.py`
- [x] **E-1/E-2 — profil `fr` + registre déclaratif** : `TypographyProfile`
      (`fr` corrigé, `none` identité déclarée), `apply_typography` via
      `get_profile` (locales `fr-CA`/`fr_FR`), normalisation puis insertion des
      espaces `: ; ! ? »`, guillemets/`title_case` protégés contre les balises —
      27/10 · preuve : `tests/unit/test_typography_properties.py`, `test_typography.py`
- [ ] **E-1/E-2 reste** : profils `en`, `es`, `de`, `it`, `ru`, `ja`, `zh`/`ko`
      dédiés et casse de titre `sentence`
- [x] **D-1 anti-spoiler à date** : alias, entités et décisions filtrés par
      `from_chapter`/`first_chapter`/`revealed_at_chapter`/`valid_from_chapter` —
      27/10 · preuve : `tests/unit/test_alias_anti_spoiler.py`, `test_assembler.py`
- [x] **Lot B — première tranche (B-2 + B-6 gradation) — score MQM et
      gradation des contrôles** : poids MQM standard (critical 25 / major 5 /
      minor 1 / cosmetic 0), densité normalisée par volume source (unité par
      profil `LanguageProfile.is_cjk` : mots en alphabétique, caractères en
      CJK), `score = 1 − min(1, densité / seuil_échec)` avec
      `MQM_FAIL_THRESHOLD` **fixé avant mesure** ; la confiance du juge
      redevient un **signal séparé** (plus mélangée au score) ;
      `DeterministicCheck.severity` (`blocking`/`warning`) : seuls les
      `blocking` déclenchent la réparation, `ratio`/`omission`/`loops`/
      `tu_vous` démarrent en `warning` (jamais de réparation déclenchée par un
      contrôle non calibré — §9), les autres gardent `blocking` (non-régression
      zh→fr) ; `QaIssue.quote` ; `qa_results.score_version`
      (`SCORE_VERSION = "mqm1-window"`, migration `0021` nullable sans backfill,
      patch `SQLITE_COLUMN_PATCHES` — avec rattrapage du patch manquant
      `term_decisions.confidence` de la migration `0020`) ; `score()` garde sa
      signature (volume en mot-clé optionnel), `route()` garde la gradation
      accepted > flagged > repair — 27/10 · preuve : `tests/unit/test_routing.py`
      (+5 : poids MQM, normalisation par volume, unités source, gradation
      `warning`), `tests/unit/test_deterministic.py` (carte des sévérités),
      `tests/unit/test_migrate.py`,
      `tests/integration/test_translation_pipeline.py` (réparation ciblée
      déclenchée par un échec **bloquant**, `warning` seul → `flagged` sans
      réparation — la réparation ciblée F10/F7/F6 est re-bâtie sur
      `cjk_residual`, `omission` ne réparant plus seul) ; **revue de code** :
      `QaOut.score_version` exposé, `original_qa` **masque** tout score d'un
      autre protocole (`score=None`, jamais de delta entre deux grilles),
      `ReviewPage` ne soustrait qu'à `score_version` identique (relecture
      webui : `tests/web/test_review.py` +1, build webui et `i18n:check`
      verts) ; ruff + `mypy --strict` verts
- [x] **Arbitrage §6.1 — empreinte de contenu des prompts dans les clés
      d'idempotence** (conflit `v5/` édition en place vs clés, tranché avant
      B-1) : `prompt_fingerprint` (`llm/client.py`) — digest du prompt
      **effectif**, patron `_seeds_digest`/`chapter_rule_idempotency_key` —
      entre dans les clés d'appel **et** de ligne de chaque étape à prompt
      fichier : map (`_map_key`, `extract.md` ou repli en code), nommage
      (`namer.md`), scène, traduction (`translate.md` + contraintes développées),
      juge (`judge.md`), réparation / seconde chance (`repair.md`), synonymes,
      `ui_locales` ; prompts en code (revue, style, résumés) inchangés
      (transchant) ; `context_hash` **non touché** (ancrage de fraîcheur :
      l'édition d'un prompt n'invalide que l'étape concernée, la re-traduction
      relève de la procédure « invalidation volontaire ») ; coût unique assumé
      (les clés changent de forme, premier rejeu sans cache) — 27/10 · preuve :
      `tests/unit/test_prompt_fingerprint.py` (+4),
      `tests/unit/test_judge.py` (`test_judge_key_tracks_prompt_content`),
      `tests/unit/test_scene.py` (`test_scene_key_tracks_prompt_content`),
      `tests/unit/test_open_fixes.py`, `tests/unit/test_second_chance.py`,
      `tests/integration/test_translation_pipeline.py` (empreinte dans
      `test_repair_keys_ignore_llm_descriptions`)
- [x] **Lot B — B-1 : prompt du juge v5** (D-Q3, constat A1) :
      `prompts/v5/judge.md` réécrit — définitions opérationnelles des **six**
      axes (accuracy, terminology, fluency, style, `locale_convention`,
      `audience`), registre sorti de `terminology` (constat A1) au profit de
      `style`, barème de sévérité avec exemples par niveau, contre-exemples
      « ne pas signaler », localisation par `segment_id`, champ `quote`,
      `confidence` = P(verdict correct) ancrée, règle « `issues` vide si aucun
      défaut » ; `QaCategory` gagne `locale_convention` et `audience` (parité
      prompt ↔ schéma) — 27/10 · preuve : `tests/unit/test_judge_prompt_v5.py`
      (+7, dont parité axes ↔ `QaCategory`, R11 sans écho de forme JSON)
- [x] **Lot B — B-3 : verdict par segment** (Q4, A3, T8) :
      `routing.segment_statuses` (accepted/flagged par segment ; doute non
      localisable → fenêtre entière flaggée, gradation B-6) ; `translations.status`
      porte le statut par segment (finalisation + publication seconde chance) ;
      compteurs par segment ; `sc_targets` focalise les segments douteux (signaux
      ∪ flaggés, repli fenêtre sans signal) ; QA de fenêtre inchangée + issues
      filtrées par `segment_id` (`review._qa_outs`) ; `is_better` départage par
      le nombre de segments `accepted` avant le score ;
      `SEGMENT_SCORE_VERSION="mqm1-segment"` (`evaluate_candidate`,
      `_original_qa_out` ne compare que segment-à-segment) ; garde
      anti-écrasement à **statut épinglé** par segment (`published_statuses` —
      un marquage humain rend le segment inéligible) — 27/10 · preuve :
      `tests/unit/test_routing.py` (+7),
      `tests/integration/test_translation_pipeline.py`,
      `tests/web/test_review.py` — **1259 tests verts** (1 skip)
- [x] **Lot B — B-4 : agrégation sans perte + confirmation** (Q5, A4) :
      clé de vote `(segment_id, category)` (**sans** sévérité), sévérité
      retenue = max des passes signalantes, description = première passe
      signante, un vote par clé et par passe ; plancher de conservation :
      `critical` vu par ≥ 1 passe (≥ 2 en mode renforcé) conservé et marqué
      `needs_confirmation` (`minor`/`cosmetic` à minorité tombent, `major` à
      minorité tombe — plancher `critical` seul, D-Q3 vise la clé sans
      sévérité) ; sévérité `critical`/`major` portée par une minorité de
      passes marquée elle aussi (revue locale : §9 « confirmation limitée aux
      critical/major à minorité de passes »), avec repli sur
      `fallback_severity` (sévérité majoritaire cumulée) si l'escalade est
      infirmée — jamais de perte d'un défaut majoritaire ; passe de
      **confirmation** dédiée
      (`prompts/v5/judge_confirm.md`, rôle `judge`,
      `ConfirmationResult` confirmé/infirmé avec citation, doute → confirme)
      qui tranche **avant réparation** dans `judge_window` (tous flux) —
      infirmé replié sur la sévérité majoritaire ou écarté (plancher seul),
      confirmé conservé avec sa marque (notes : compte) ;
      idempotence `(segment_id, category, version, modèle)` +
      `prompt_fingerprint` du prompt **effectif** (§6.1, jamais le texte) ;
      amorces réordonnées (3 premières : exactitude+complétude,
      terminologie+noms, résidus+fluidité — A5) et ramenées à 10
      (`JUDGE_PASSES_MAX=10`) ; `sanitize_judge_result`/`merge_judge_results`
      harmonisés (clé sans sévérité, doublon = max, sans perte) ;
      `QaIssue.needs_confirmation` hors schéma du juge — 27/10 · preuve :
      `tests/unit/test_judge.py` (+8), `test_judge_guard.py` (+1),
      `test_judge_prompt_v5.py` (+3)
- [x] **Lot B — B-5 : contrôles génériques sans LLM** (Q6, A5, A13) :
      `qa/generic.py` (pur, seuils passés par `GenericThresholds` depuis
      `Settings`) — 7 contrôles gradués : `copy_of_source` (rapidfuzz
      épinglé 3.14.6, hors formes `keep` et `author_note`), `target_script`
      (`LanguageProfile.script`, nouveau champ), `target_language_id`
      (`lingua`       épinglé 2.2.0 en extra, drapeau + seuil de confiance, détecteur
      construit une fois, inertie explicite), `encoding` en `blocking` ;
      `meta_text` (auteur/
      éditeur + « Voici la traduction », fences, raisonnement, JSON),
      `balanced_delimiters` (comparé à la source : seules les ruptures
      introduites par la traduction, revue locale), `ngram_repetition`
      (seuil échelonné par taille de motif + garde source : rhétorique et
      anaphores épargnées) en `warning` ; intégrés en
      fin de `run_deterministic_checks` (17 contrôles), seuils
      `generic_*` dans `Settings`/`SETTING_SCHEMAS` (fixés avant mesure),
      libellés en/fr (913 chaînes) — 27/10 · preuve :
      `tests/unit/test_generic.py` (+14),
      `tests/unit/test_deterministic.py`, `tests/unit/test_config_store.py`
- [ ] **Lot B — reste** : **B-6 reste** :
      collecte exhaustive par contrôle, re-juge renforcé sur confiance basse ;
      **B-7** contexte étendu du juge (blocs arc + continuité) ; **B-8** jeu
      annoté + calibration ; **B-9 reste** : `check_ratio` par famille de
      scripts, `check_numbers` à frontières, `check_dialogue_punctuation` via
      `TypographyProfile`
- [ ] **Lot E — typographie/export** : `TypographyProfile` (fr corrigé, en, es, de, it, ru,
      ja…) ; titres de chapitre/œuvre traduits (segment `title`) ; notes d'auteur
      persistées ; profils ko/ru/de/es/it/pt ; EPUB (TOC hiérarchique, JSONL complet)
- [ ] **E-5b — paratexte de traducteur/éditeur (V12)** : règle `CleanerRules.author_note` du
      profil `en` (et `fr`) + repli **structurel** agnostique du script (même ligne courte
      en tête de ≥ 80 % des chapitres) ; rien supprimé sans trace. **Constat mesuré** sur
      `example/` : `Translator: … Editor: …` présent dans 20/20 chapitres anglais, ingéré
      aujourd'hui comme récit
- [ ] **E-5c — alignement inter-versions (V13)** : appariement par chapitre, aligneur
      paragraphe différé (voir 4quater V-11/V-12)
- [ ] **Lot C — genre** : genre/pronoms/honorifiques/auto-désignation extraits, versionnés,
      hachés, rendus ; matrice d'appel dirigée ; contrôle d'accord (`warning` puis
      `blocking`) ; édition webui
- [ ] **Lot D — contexte** : anti-spoiler à date (alias, décisions) ; index d'alias
      source-aware ; fusions avec contexte sans plafond silencieux ; homonymes/titres
      évolutifs ; fiches bornées ; guide de style sur extraits ; résumés par la tête +
      état de fin d'arc ; noyau et budget de préfixe ; delta d'entités par arc
- [ ] **Lot F — prompts** : traduction v5 par blocs de profil ; lecture de la scène ; type
      de segment dans la fenêtre ; réparation à contexte complet et locale ; fenêtrage
      adaptatif de la traduction ; continuité inter-arcs étiquetée ; escalade
      proportionnelle ; politesse par profil
- [ ] **Lot G — audit** : boucle audit → correction → ré-audit bornée (persistée) ; audit
      de dérive stylistique (stylométrie + LLM échantillonné) ; règles à date et par segment
- [ ] Évaluation : ablation **par lot**, jeu annoté par paire + œuvre peu diffusée,
      seuils fixés avant mesure (`second_chance_min_gain`, `seuil_échec` MQM, similarité
      `copy_of_source`, poids MQM, `audit_max_rounds`)

## 4quater. Validation des hypothèses ◇ — en cours, V-1 à V-7 et V-11 livrés 27/10 (`docs/plan-validation-hypotheses.md`)

Chaque ◇ du plan qualité a un mécanisme **classé par ce qui peut la trancher** : **P**
(propriété, CI) · **M** (mesure déterministe, sans LLM) · **J** (jugement, hors CI).
Les tests de classe P s'écrivent **avant** les lots qu'ils guident.

- [x] V-1 dépendance `hypothesis` (dev, épinglée) + profils `ci` (dérandomisé) / `explore` — 27/10
- [x] V-2 propriétés de typographie par profil, inventaire dérivé du registre (H1) — 27/10
- [x] V-3 exhaustivité du `context_hash` par mutation + inventaire pydantic (H4) — 27/10
- [x] V-4 anti-spoiler des alias, propriété (H3) — 27/10
- [x] V-5 `evaluation/probes.py` : `ProbeResult`, sondes `variant_cap` (H2),
      `hard_window_rate` (H7), `typography_delta` ; `_git_commit` déplacé dans
      `factory/provenance.py` — 27/10
- [x] V-6 banc construit `tu_vous` (précision **et** rappel) (H6) — 27/10 · preuve :
      `tests/unit/test_tu_vous_cases.py`, `test_probes.py`, `test_continuity.py`,
      `test_typography_properties.py`, `test_context_hash_coverage.py`,
      `test_alias_anti_spoiler.py` ; suite complète : **1132 passés, 1 ignoré**,
      `ruff` et `mypy --strict` verts
- [x] **V-7 sonde `ratio_calibration`** prête à consommer un JSONL (H5) : réutilise
      le contrôle réel `check_ratio` (bornes de la paire, sinon
      `_DEFAULT_RATIO`), quantiles 1 %/99 % par famille de scripts **proposés**
      (jamais mutés), taux de faux positifs bornes actuelles/proposées,
      `skipped` sans données ; lecteur `ratio_records_from_jsonl` (consomme le
      JSONL de V-11) ; premier jeu réel : `example/` (zh→en, **ne calibre pas
      zh→fr**) via V-11 — 27/10 · preuve : `tests/unit/test_probes.py`
- [x] **V-11 `evaluation/parallel_corpus.py`** : chargeur réutilisant
      `parse_epub` (pas de second parseur), appariement **par index de
      chapitre** (chapitres non appariés ignorés), crédits retirés de façon
      **configurable** (`DEFAULT_CREDIT_PATTERNS`, motifs paramétrables), JSONL
      `{chapter, source_chars, target_chars, …, langues résolues}` ; tests sur
      extraits minimaux synthétiques (**jamais** `example/`, ignoré par git,
      œuvre protégée) — 27/10 · preuve : `tests/unit/test_parallel_corpus.py`
- [ ] V-12 (différé) aligneur paragraphe monotone — décidé sur les données de V-11
- [ ] V-8a `JudgePass` persiste les clés d'issues par passe (prérequis de l'accord inter-passes)
- [ ] V-8 `reliability_table` + `ece` ; sonde `judge_agreement` (H9)
- [ ] V-9 sonde `judge-length-bias` + transport stub biaisé/neutre ; commande `probe` (H8)
- [ ] V-10 rapports `artifacts/probes/…`, onglet « Sondes » de l'écran Évaluation
- [!] **Non automatisable en CI** (encadré, pas tranché) : H8, H9, H10 ; le jeu annoté
      humain (≥ 30 segments/paire) reste à constituer par l'opérateur

## 5. Orchestration, reprise, parallélisme — terminé (16–22/10)

- [x] **M3 Durable** : `BookWorkflow`/`ArcWorkflow`/`ChapterWorkflow`, `continue-as-new`,
      activités idempotentes, retries/backoff/timeouts, reprise après crash, budget sur
      signaux Temporal ; coupure en plein run sans doublon — 16/10
- [x] **M4** : concurrence `arc_concurrency`, continuité d'arc, couture, audit
      (`arc_audit`), invalidation (`context_hash` → `stale`, file priorisée) — 16/10
- [x] `JobManager` (webui + CLI) : pause coopérative, **arrêt dur** (annulation tâche +
      workflow, `canceled`, tentative journalisée), reprise sans perte (appels payés
      repris du cache), retry avec backoff (`FACTORY_LLM_RETRY_BACKOFF`), crash recovery
      (`recover()` sans réclamer les jobs CLI), verrou « étape déjà en cours » — 18–20/10
- [x] Parallélisme des appels LLM : `fan_out` (ordre des unités, session par unité) sur
      les 10 sites, `FACTORY_LLM_PHASE_CONCURRENCY` distinct du plafond, commits aux
      frontières d'étape (deadlock SQLite), pool DB dimensionné, **stabilisation M4**
      (point fixe multi-arcs, re-run = zéro appel) — 20/10 (`rapport.md` §4)
- [x] **Pipeline complet depuis la fiche œuvre** (22/10) : stage `pipeline` (ingest →
      prepass → translate → audit → export), **arrêt à la première erreur**,
      **jamais de reprise à zéro** (étape déjà faite et valide = sautée : bible gelée,
      traductions à jour, empreinte d'entrées pour audit/export), `ingest` (destructrice)
      conditionnelle, options par étape, refus explicite du mode durable en chaîne,
      verrou pipeline ↔ étapes, garde-fou budget — `tests/orchestration/test_pipeline_chain.py`
- [x] **« Arrêter et lancer » sur job actif** (`stop_active`, opt-in confirmé) — 22/10.
      Le dialogue nomme **tous** les conflits (liste calculée par le serveur,
      `GET /works/{id}/jobs/conflicts`) et l'arrêt est lié aux jobs **confirmés**
      (`stop_job_ids`) : un conflit apparu entre-temps est refusé avant tout arrêt
      (jamais d'arrêt silencieux). Refus sans effet de bord si un job tourne dans un
      autre processus : son arrêt devient `stopping` (coopératif, prochain point de
      contrôle) et **garde le verrou** jusqu'à prise d'effet ; `POST /jobs/{id}/stop
      {force: true}` ferme la ligne si le processus exécutant est mort
- [ ] Harmonisation de la reprise : chemin CLI (point fixe) vs `BookWorkflow`
      (staleness résiduelle laissée à l'audit) — `rapport.md` §4

## 6. Webui W1–W8 — terminé (18–22/10)

- [x] **W1** Socle : FastAPI + auth sessions révocables (argon2, CSRF, en-têtes, journal
      d'audit), rôles admin/editor/reader, front React/TS/Vite, CLI `web` — 18/10
- [x] **W2** Pilotage : jobs pause/reprise/arrêt/relance, SSE + rejeu, timeline avec
      conséquences, progression fine (`jobs.progress`), la CLI crée ses jobs — 18–22/10
- [x] **W3** Bible éditable + assistant synonymes (rôle `analyst`, tracé) — 18/10
- [x] **W4** Relecture bilingue (édition humaine `attempt+1`, re-traduction ciblée),
      audit/invalidation, export + téléchargements confinés — 18/10
- [x] **W5** Durcissement (CSP, bornes de corps, cookies), `deployment.md`, conf LLM
      consultable/testable — 18/10
- [x] **W6 Parité des actions** : import asynchrone (202 + job, rapport), bible complète
      (5 familles, `0010`), évaluation (bench + calibration), provenance (appels,
      payloads, `runs`), budget (badges + commandes), options de stages, archivage +
      purge, thème clair/sombre (CSP-compliant), système (health, sessions) — 18–20/10
- [x] **W7** Aide contextuelle (≈ 90 sujets, mode « mots simples », guide `/guide`,
      amorçage + colonne « Suite », dialogues de conséquences) — 21/10
- [x] **W8** Interface multilingue (EN par défaut, bundles `locales/` + `i18n:check`,
      ajout de langue par le modèle configuré, `POST /api/locales`) — 21/10
- [x] Séries en webui : import avec relation, badges, encart série + actualisation
      d'héritage — 21/10
- [x] **W9 Refonte UI/UX** : design system (jetons + composants), shell à rail latéral,
      fiche œuvre = vue pipeline unifiée (étapes + jobs + commandes fusionnés),
      parité 100 % des fonctionnalités — docs/rapport-ui.md — 22/10
- [x] Relecture des chapitres flaggés : `chapters.status` resynchronisé après édition/
      marquage humain (le drapeau ne s'effaçait qu'à la prochaine traduction), entrées
      directes (badge d'onglet Relecture, encart « Suite », panneau chapitres, chapitre
      flaggué ouvert par défaut) — 22/10
- [x] Contexte d'utilisation en relecture : expressions du passage (entités + décision
      de terminologie), occurrences dans l'œuvre par entité (index `segment_terms`, repli
      source) ou par texte libre, traduction finale incluse — `GET /expression-usages` — 22/10
- [x] Relecture en deux temps : la proposition manuelle devient un **brouillon** soumis
      au juge (déterministe + MQM, issues/confiance/score consultables), l'acceptation
      définitive est une promotion explicite (`evaluate=true` puis `status=accepted|flagged`)
      — 22/10
- [x] (P3 volontaire) Édition de la conf depuis l'UI — d'abord **non retenu**
      (22/10), puis **retenu et implémenté** par la migration LiteLLM
      (`docs/plan-migration-litellm.md`, D-M1) : la configuration LLM (backends,
      modèles, rôles) et les réglages applicatifs vivent **en base**, édités par
      la partie admin de la webui (écran « Modèles ») ; `models.yaml` est
      **supprimé** (fichier, repli de démarrage et import — D-M29), `.env` se
      réduit à `FACTORY_DB_URL` + `FACTORY_SECRET_KEY` — 25/10

## 7. Séries littéraires — MVP terminé (21/10)

- [x] P0 socle (`0013_work_relations`, provenance `origin_*` sur 7 familles) ·
      P1 déclaration (CLI `--relation`, API, validations D7, `inherit refresh`) ·
      P2 héritage du lexique (copie `auteur="inherited"`, profils sequel/same_universe/
      prequel, anti-spoiler, divergence `human` jamais écrasée) · P3 contexte
      (résumé lu à travers, blocs dans le préfixe et la scène, `(ref, version, kind)`
      dans `context_hash`/`scene_hash`) · P4 webui + i18n · P5 tests (24 scénarios)
- [ ] Hors MVP : audit de dérive inter-ouvrages, « contexte série » dans les prompts
      d'extraction (`v5`), vue « série » groupée, table `universes`, export glossaire
      marquant l'hérité

## 8. Modèles, coûts, schémas de sortie — terminé + gates (20–23/10)

- [x] Regroupement par modèle (`rapport.md` §6) : écrivain Nemotron UD-Q4_K_XL unique,
      juge **`lfm2.5-8b-a1b`** dédié sans raisonnement (famille ≠ écrivain),
      rôles `reviewer`/`summarizer`, règle de famille générale, garde-fous
      `family_conflicts`, porte d'affinité bornée en équité (`llm/affinity.py`),
      sondes de contamination en deux vagues, `models.yaml` **version 6** — 20–21/10
- [x] Prix réels (`pricing`), remise batch, budget 90/100 %, CLI `cost` — 18/10
- [x] Schémas de sortie (`rapport.md` §7) : F1–F15 traités ou assumés (F5/F8/F14),
      `output_mode` tool_call/json_schema/auto dans le `spec`, juge loté
      dynamiquement (mode fixe 25 conservé pour compatibilité),
      `max_token` par rôle, sorties tronquées refusées + réparées, prompts **`v4`**
      (v1–v3 figés), `CONTEXT_RENDER_VERSION=2`, `MAP_INPUT_VERSION=2`,
      `STYLE_INPUT_VERSION=3` — 21/10
- [x] **Fenêtrage dynamique du juge** : paragraphes/IR inchangés, lots contigus
      dimensionnés par contexte du modèle + `max_token` du rôle + sortie publiée,
      marges et bornes qualité, réserve de raisonnement, défauts conservateurs,
      limites épinglées aux rôles et manifestes (re-jeux des anciens manifestes
      idempotents), clés par lot préservant le cache des lots inchangés, division
      simultanée des lots tronqués sans rejeu du parent connu ni relecture des
      succès du balayage — 26/10 · preuve : `tests/unit/test_judge_batching.py`,
      `tests/unit/test_config_store.py`, `tests/unit/test_freeze.py`,
      `tests/integration/test_translation_pipeline.py`
- [!] **Bascule du juge au fenêtrage dynamique** : les clés historiques fixes ne
      sont pas reprises par le chemin dynamique ; une reprise ou réparation après
      déploiement re-juge donc ses fenêtres. Coût initial **à annoncer avant le
      pilote** et déploiement sans anciens/nouveaux workers sur un même run.
- [!] **Invalidation par changement de `spec`** : changer le modèle de l'écrivain
      re-traduit tout le corpus (invariant 6) — **à annoncer avant le pilote**
- [x] **Seconde chance sur les segments flaggés** (`rapport.md` §6) : rôle
      `second_chance_translator` (`unsloth/qwen3.8-27b`, famille `qwen` ≠ `nvidia`
      écrivain ≠ `lfm` juge, `models.yaml` **version 7**), contraintes **bloquantes
      au chargement** (modèle ≠ traducteur, ≠ repli du traducteur, famille ≠ juge et
      ≠ traducteur ; aussi rapportées par `family_conflicts`), gate
      `FACTORY_SECOND_CHANCE` **off par défaut** (ablation A/B), tentative guidée
      unique (`repair_window` + clés `second_chance_*`, `attempt = max + 1`),
      re-QA complet, sélection `routing.is_better` (`accepted` > `flagged` > `repair`,
      score, statu quo), tentative écartée conservée `superseded`, compteurs
      `second_chance_used`/tentatives/coûts (stages, bench, `BookSummary`) — 22/10 ·
      preuve : `tests/unit/test_second_chance.py`, `tests/unit/test_roles.py`,
      `tests/unit/test_routing.py`,
      `tests/integration/test_translation_pipeline.py` (rescue `attempt=2`, statu
      quo + bornage, gate off)
- [x] **Seconde chance différée et groupée** (`rapport.md` §6) : les candidats (gate
      ouvert + fenêtre flaggée) sont collectés par `_translate_chapter` puis traités
      en un **lot contigu** en fin de run (`_run_second_chance_phase`, après les
      fenêtres et la couture, avant l'audit ; wrapper mono-chapitre `translate_chapter`
      inchangé en pratique) — pas d'alternance traducteur ↔ modèle de seconde chance ;
      **garde anti-écrasement** (la ligne publiée par la passe de traduction doit être
      la ligne courante, encore `flagged`, sans brouillon humain — une édition ou
      proposition humaine gagne toujours) ; sémantique et clés inchangées (une
      tentative par fenêtre par run, `routing.is_better`, `second_chance_key`/
      `second_chance_row_key`, compteurs d'ablation) ; continuité N-1 du traducteur =
      état **pré-SC** du chapitre précédent (assumé) — 23/10 · preuve :
      `tests/integration/test_translation_pipeline.py`
- [ ] Gates : VRAM/résidence des deux poids + KV caches ; template Nemotron
      (`metadata.enable_thinking`, `effort_ladder`) ; calibration du juge ; métrique de
      bascules ; mesures de validation chiffrées (`rapport.md` §4 et §7) ;
      A/B qualité/coût du fenêtrage dynamique contre le mode fixe 25 sur corpus réel
- [ ] **Seconde chance — avant activation par défaut** : A/B avec
      `FACTORY_SECOND_CHANCE=1` (taux de flaggés résolus sans humain, coût par
      segment accepté, score MQM en aveugle) + recalibration du juge
      (`POST /api/calibrate`) sur des sorties du modèle de seconde chance

## 9. Étapes opérateur / hors code — ouvertes (un seul endroit)

- [ ] Calibration du juge : jeu annoté ≥ 30 segments (objectif 200), aveugle, œuvre
      témoin peu diffusée → `factory calibrate` / `POST /api/calibrate` → ajuster
      `CONFIDENCE_THRESHOLD` (couvre A4, C2.1, M6 « relecture en aveugle »)
- [ ] Pilote de coût **20 chapitres** (`bench --witness`, tarifs réels, coût/durée
      réels) → extrapolation à l'échelle (couvre M2/M4 « critères corpus »)
- [ ] Fumée E2E non-chinoise : EN→FR puis FR→EN
- [ ] Re-pilote de coût par paire (R8) + calibration `RATIO_BOUNDS` sur ja→fr
- [ ] Attestation R1 : cohérence des données existantes après migration `0004` sur
      PostgreSQL (cohérence des références)
- [ ] Sauvegarde `pg_dump` planifiée + test de restauration
- [ ] Projet d'évaluation M6 à constituer : accord inter-annotateurs + tests
      statistiques sur les écarts (outillage κ prêt), œuvre témoin + notoriété
      consignée (`is_witness`, avertissement « TÉMOIN CONTAMINÉ »)

## 10. Risques à surveiller (à cocher à chaque jalon)

- [ ] Coût du pilote dans les prévisions (sinon : Batch, caching, repli)
- [ ] Dérive stylistique mesurée sur échantillons à intervalles réguliers
- [ ] Qualité de la pré-passe (collisions résiduelles = 0)
- [ ] Biais du juge calibré sur le jeu annoté (minimum `MIN_ANNOTATED=30`, objectif 200)
- [ ] Limites de débit fournisseur (jetons RPM/TPM, backoff, fallback)
- [ ] Modèle épinglé dans le manifeste, alerte sur changement en cours de run

## 11. Historique

Fusion du 22/10/2026 : les journaux détaillés (M0–M7, W1–W8 datés, incidents w009,
EPUB `en_US`, deadlocks SQLite, etc.) sont décrits dans `docs/rapport.md` ; les
documents `CHECKLIST-sota.md`, `CHECKLIST-multilingue.md`, les six rapports et les notes
de reprise `STATUS_*.md` ont été absorbés puis supprimés. Dates clés : socle 15/10 ·
multilingue 16/10 · durable 16/10 · webui 18–22/10 · SOTA 18/10 · séries 21/10 ·
schémas v4 21/10 · parallélisme 20/10 · pipeline complet 22/10.
