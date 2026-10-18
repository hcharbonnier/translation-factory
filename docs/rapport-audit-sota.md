# Rapport d'audit — pipeline vs état de l'art 2026, plan de correction

Document d'audit · 18 octobre 2026 · Statut : **proposé**
Périmètre : code existant (M0–M5, `src/factory/`), comparaison avec la littérature 2025–2026
(traduction littéraire par LLM). Aucune modification de code n'est incluse ici : ce document
fixe le constat et le plan de correction à venir.

Références : `AGENTS.md` (invariants 1–9), `docs/architecture.md`, `docs/implementation-plan.md`,
`docs/CHECKLIST.md`. Plan connexe : `docs/plan-webui.md` (web UI, ordre de priorité à arbitrer §7).

---

## 1. Verdict global

| Dimension | Niveau | Commentaire |
|---|---|---|
| Ingestion / IR / IDs stables | **SOTA** | Meilleur que la plupart des outils open-source équivalents |
| Idempotence / invalidation par hash | **SOTA** | Approche « build », rare dans le secteur, décisive pour ablations |
| Assemblage de contexte | **SOTA en conception**, lacunes d'exécution | 5 blocs + préfixe cache = bon pattern ; résumés arc/œuvre jamais produits |
| Bible / terminologie | **Correct** | Injection par prompt + vérification mécanique faible ; pas de fusion d'alias |
| Traduction (workflow) | **Correct** | Passe forte + réparation bornée = bon compromis ; pas de triage ni raffinement ancré |
| QA | **Correct** | 2 étages bien conçus ; juge unique non calibré |
| Évaluation (bench, protocole) | **Faible** | Pas stratifié, pas de métriques littéraires, pas de contrôle de contamination |
| Coût / observabilité | **Faible** | `estimate_cost` = 0.0 → budget inopérant ; échecs LLM non journalisés |

Synthèse : les **fondations sont au-dessus du standard 2026** ; les manques se concentrent sur
la **résolution d'entités**, l'**enforcement mécanique de la bible**, le **routage adaptatif par
difficulté**, et une **évaluation digne du littéraire**.

## 2. Méthode

- Lecture systématique du code : `context/`, `translation/`, `qa/`, `prepass/`, `audit/`,
  `export/`, `llm/`, `temporal/`, `ingestion/`, `evaluation/`, `prompts/v2/`, `tests/`.
- Comparaison avec la littérature 2025–2026 : WMT23–25 (tâche littéraire zh→en, terminologie,
  QE), LitEval-Corpus (NAACL 2025), SEGALE (EMNLP 2025), TEaR (NAACL 2025 Findings),
  GEMBA-MQM V2 (WMT25), PAR3 / LiTransProQA / TREQA, TransAgents (TACL 2025), Loong (2026),
  études de mémorisation (L2M2 2025, OWL EMNLP 2025), outils open-source (SakuraLLM,
  TranslateBooksWithLLMs, epublate, Tolmach, BookLLM…).
- Étiquettes d'évidence : **[forte]** (répliquée / évaluée humainement), **[émergente]** (études
  isolées / préprints), **[anecdotique]** (retours de praticiens convergents).

---

## 3. Ce qui est déjà SOTA — ne pas y toucher

1. **Invalidation façon build** (`audit/invalidation.py`, `context_hash` sur IDs/versions
   uniquement, `assembler._context_hash`). Aucun outil open-source du secteur ne fait mieux ;
   socle des reprises, ablations et reproductibilité.
2. **Fiches personnages à date** (`assembler._facts_a_date`, `CharacterFact.revealed_at_chapter`).
   Exactement le pattern émergent 2026 (mémoire d'entités à gating temporel) ; à conserver et
   à enrichir, jamais à remplacer par un RAG.
3. **Préfixe stable + prompt caching** (`_block_prefix` en tête, blocs 3–5 variables).
   Pratique de référence pour les gros volumes (cache ≈ 0,1× coût en lecture).
4. **Typographie déterministe hors LLM** (`export/typography.py`). Les LLM ne produisent jamais
   correctement espaces insécables et guillemets français ; le post-traitement est la bonne réponse.
5. **Séparation famille juge ≠ traducteur** (rôle dédié + avertissement `family_conflict` dans
   `llm/roles.py`). Biais d'auto-préférence documenté (Panickssery 2024 ; DBG, EMNLP 2025).
6. **QA déterministe avant LLM** (`qa/deterministic.py`, 9 contrôles gratuits) : alignement,
   balisage inline, résiduel de script, ratio, nombres, noms, boucles, ponctuation, tu/vous.
7. **Structure de coût** : préfixe cacheable, Batch API idempotente (`llm/batch.py`),
   journal `llm_calls`, sémaphore de concurrence partagé.

---

## 4. Écarts vs SOTA 2026

### A. Évaluation et juge — le point le plus en retard

| # | Écart | Constat dans le code | Évidence |
|---|---|---|---|
| A1 | Juge unique, un seul passage, non calibré | `qa/judge.py` : un appel par fenêtre ; pas d'agrégation | GEMBA-MQM V2 (WMT25) : 10 notations/segment + agrégation ; jugement unique instable **[forte]** |
| A2 | MQM pur insuffisant pour le littéraire | Aucune mesure de littéralité/diversité | LitEval (NAACL 2025) : MQM mal juge ~60 % des traductions humaines ; BWS identifie l'humain à 80–100 % **[forte]** |
| A3 | Bench non stratifié, aucun contrôle de contamination | `evaluation/bench.py` : bloc contigu de chapitres (`_sample_work`) ; `AGENTS.md` promet dialogues/action/poésie/lore | Mémorisation corrélée à la popularité des œuvres (L2M2 2025 ; OWL 2025) : les web-novels célèbres sont les pires témoins **[forte]** |
| A4 | Pas de détection d'omission documentaire | `check_ratio` à bornes larges (0,4–4,0) seulement | Ratio nul-aligné (SEGALE, EMNLP 2025) = métrique pratique des omissions en long contexte **[forte]** |
| A5 | Pas de métrique QA-based littéraire | Bench = comptages accepté/flaggé uniquement | TREQA / LiTransProQA rétablissent l'ordre humain > machine que les métriques à référence inversent **[émergente]** |

### B. Bible / terminologie — enforcement trop fragile

| # | Écart | Constat | Évidence |
|---|---|---|---|
| B1 | Vérification des termes par sous-chaîne | `qa/deterministic.check_names` et `audit/arc_audit.check_term_variants` : `_normalize(target_form) in _normalize(fr)` → faux positifs (« Secte » matche partout) et faux négatifs (flexion) | Injection par prompt = probabiliste (glossaire ignoré silencieusement, 6 orthographes/chapitre documentées) ; la vérification mécanique robuste est le filet **[forte]** |
| B2 | Pas de fusion d'alias / résolution d'entités | `prepass/reduce.py::group_by_form` : regroupement par forme normalisée exacte ; `林黛玉` et `黛玉` = 2 entités ; l'alias table contient toujours 1 alias = forme canonique → l'Aho-Corasick ne peut pas matcher les variantes | En zh/ja/ko : nom + prénom d'emprunt + titre + surnom ; la résolution d'alias doit précéder le matching **[forte]** |
| B3 | `relations` et `risks` extraits puis jetés | `prepass/map.py` les produit (schéma `ChapterExtraction`) ; aucun consommateur (grep : aucune table, aucun usage) | Les `risks` (poésie, chengyu, jeux de mots) sont le signal de routage attendu ; `relations` = cohérence des liens/genres de pronoms **[émergente]** |
| B4 | `AddressRule` (tu/vous) sans producteur | Table lue par prompt, QA et audit ; **aucun code n'écrit de ligne** → check « vouvoiement » dormant | WMT25 (En→Ja) : liens inter-personnages → pronoms 25,6 % → 61,6 % ; les honorifiques suivent la relation locuteur↔interlocuteur **[forte]** |
| B5 | Revue limitée et conseil sous-informé | `prepass/review.py` : `TOP_N = 200` décisions seulement ; collisions résiduelles (`collision_count`) jamais résolues ; `council` reçoit `entity_id` + proposition, sans forme source ni type | — |

### C. Workflow de traduction — pas de routage adaptatif

| # | Écart | Constat | Évidence |
|---|---|---|---|
| C1 | Effort de raisonnement uniforme | `translate.md` identique pour une réplique et pour un poème ; `reasoning_effort` fixe par rôle | TwT (ACL 2026) : dépenser le « thinking » sur les passages durs (poésie, chengyu, registre soutenu), −32 à −60 % de tokens **[émergente]** |
| C2 | Pas de raffinement ancré source | Boucle traduire → QA → réparer bornée (bon compromis), mais pas de draft-then-refine | TEaR (NAACL 2025) : raffinement ancré source > self-refine aveugle ; >2 tours dégradent **[forte]** |
| C3 | Pas de QE de triage | Tout segment subit juge LLM systématique | Cascade QE (« Translate Smart, not Hard », EMNLP 2025) : qualité ≈ 70B en appelant le fort sur 30–50 % des segments **[forte]** |
| C4 | Pas d'exemplaires de style | Contexte = bible + résumés uniquement | Loong (2026, « Exemplars ») : paires déjà traduites dans le même registre = meilleure défense contre la dérive stylistique **[émergente]** |

### D. Contexte long / mémoire — lacunes d'exécution

| # | Écart | Constat |
|---|---|---|
| D1 | Résumés arc/œuvre lus mais jamais écrits | `translation/pipeline._arc_summary` cherche `scope="arc"` ; le pré-passe ne produit que `scope="chapter"` → le bloc ARC de l'assembler est **toujours vide** (invariant 3 partiellement inopérant) |
| D2 | Guide de style sur échantillon minuscule | `prepass/style_guide.py` : distribution de registre + **3 premiers** résumés de chapitre → voix narrative déduite de 0,3 % du corpus sur 1 000 chapitres |
| D3 | Fiches persos jamais enrichies après le pré-passe | `character_facts` figés sur le bloc initial ; les chapitres suivants n'alimentent aucune fiche |

### E. Infrastructure — deux corrections bloquantes

| # | Écart | Constat | Conséquence |
|---|---|---|---|
| E1 | Coût toujours 0.0 | `llm/gateway.estimate_cost` : `rate = 0.0` (« à configurer en M2 ») | `Budget.check/status` et paliers pause 90 % / stop 100 % **jamais déclenchés** ; extrapolation du bench non fiable (risque n°1 d'`AGENTS.md`) |
| E2 | Échecs LLM non journalisés | Seuls les succès atteignent `llm_calls` (`gateway._call_model`) ; batch : idem | Provenance incomplète, contraire à l'invariant 9 et à la convention « journaliser chaque appel » |

### F. Corrections mineures

- `prepass/reduce.persist_facts` : hache `fact.entity` **brute** alors que les entités sont
  hachées sur la forme **normalisée** → faits orphelins silencieusement perdus par `load_bible`.
- Batch vs sync asymétriques : batch = `response_format: json_object` (pas de tool-calling),
  sans fallback ni retry ; sync = tool-calling + fallback + 2 tentatives.
- `_freeze` (prepass/pipeline.py) : upsert d'une ligne `Run` unique, `bible_version` hardcodée `1`
  — pas le journal append-only promis ; deux notions de « version de bible » coexistent
  (celle du `context_hash` = `max(versions décisions, style)`).
- Prompts rédigés en français avec noms de langues interpolés : généralisation « toute langue
  cible » partielle (seuls typographie et politeness sont pilotés par profil).
- `ingestion/arcs.py` : `MAX_ARC_SIZE=100` non appliqué aux arcs à frontières naturelles.
- Tests : `tests/unit/test_review.py` ne couvre que `detect_collisions` — le flux
  judge/council (le plus coûteux et critique qualité) est non testé.

---

## 5. Recommandations priorisées

- **P0 (corriger avant de figer la webui)** : B2 (fusion d'alias), D1 (résumés arc), E1+E2
  (coûts réels, journalisation des échecs), B1 (vérification mécanique des termes),
  B4 (matrice d'appel automatique).
- **P1 (qualité de traduction)** : A1 (juge multi-pass + calibration), C1 (routage adaptatif),
  B3 (consommer risks/relations), A4 (détection d'omission), A3 (bench stratifié + contamination).
- **P2 (SOTA avancé)** : C2 (raffinement ancré sur segments à risque), C4 (exemplaires de style),
  A2+A5 (littéralité/diversité + métrique QA-based), D3 (enrichissement des fiches par arc),
  C3 (QE de triage).

---

## 6. Plan d'implémentation de correction

Jalons **C1–C3** (P0 → P2). Chaque tâche respecte les invariants 1–9 ; les clés d'idempotence
et d'invalidation restent calculées sur IDs et versions (invariant 1/6) — tout changement de
prompt ou de modèle re-traite naturellement les segments concernés.

### C1 — Corrections bloquantes (P0)

**C1.1 Résolution d'alias et fusion d'entités** *(B2)*
- `prepass/reduce.py` : après `group_by_form`, passe de regroupement des variantes
  (alias → entité canonique) — règles d'abord (préfixe/suffixe de noms courants, titres),
  validation LLM (rôle `analyst`, schéma `AliasResolution`) pour les cas ambigus, idempotent
  par clé sur `(work, form, prompt_version, model)`.
- `persist_entities` : stocker **toutes** les formes d'alias (et non une seule) dans `aliases`
  → l'`AliasIndex` Aho-Corasick matche les variantes naturellement.
- Règle de stabilité : la fusion crée/maj des alias sans toucher à l'ID des entités canoniques
  déjà décidées (les `TermDecision` existantes restent valides).
- Tests : `林黛玉`/`黛玉` → 1 entité ; idempotence ; non-fusion des homonymes distincts.
- Critère : sur le smoke test 2 chapitres, aucune entité dupliquée par variante ; alias table
  multi-formes détectée par l'index.

**C1.2 Résumés d'arc et d'œuvre** *(D1)*
- `prepass/pipeline.py` : après le map, étape de réduction des résumés de chapitre →
  résumé d'arc (`scope="arc"`, `ref_id=f"{work_id}.a{index:02d}"`) et résumé d'œuvre
  (`scope="work"`), par map-reduce LLM (rôle `analyst`), append-only versionné.
- Cohérence : `translation/pipeline._arc_summary` et `audit/invalidation._recompute_hash`
  consomment désormais un résumé réel → le `context_hash` change (re-traduction naturelle des
  chapitres déjà traités avec un bloc ARC vide — comportement attendu, invariant 6).
- Tests : présence des 2 scopes après pré-passe ; le bloc ARC de `assemble_context` n'est plus vide.
- Critère : `bible.summaries` contient ≥ 1 résumé par arc sur l'œuvre de test.

**C1.3 Coûts réels et budget** *(E1)*
- `models.yaml` : tarif entrée/sortie par modèle (et remise batch ×0.5 existante).
- `llm/gateway.estimate_cost` : calcul depuis la table de tarifs (défaut 0.0 + warning si
  modèle inconnu, pour ne pas casser les tests stubs).
- Vérifier la chaîne `Budget.check/status` → paliers 90 %/100 % réellement déclenchables ;
  `evaluation/bench.py` : extrapolation coût désormais fiable.
- Tests : coût calculé ; palier `pause`/`stop` atteint avec un stub de tarif.
- Critère : `translate-factory cost` affiche un coût non nul sur un run stub avec tarifs.

**C1.4 Journalisation des échecs LLM** *(E2)*
- `llm/gateway._call_model` : ligne `llm_calls` avec `status="error"` à chaque tentative échouée
  (y compris retries et fallback) ; idem dans `llm/batch.py` pour les lignes en échec.
- Les clés `status="ok"` restent seules éligibles au cache ; la reprise ne re-soumet que les échecs.
- Tests : retry → 2 lignes (1 error, 1 ok) ; pas de doublon d'appel réussi.

**C1.5 Vérification mécanique des termes (flexion)** *(B1)*
- Nouveau module `qa/term_check.py` : correspondance `exact | inflectable | preferred`
  (sous-chaîne stricte, lemmes/pluriels pour les formes fléchies en cibles flexionnelles,
  insensible casse/espaces comme aujourd'hui).
- Remplace le substring de `qa/deterministic.check_names` et `audit/arc_audit.check_term_variants`
  ; signale les insertions parasites (bon terme ajouté + mauvais terme non retiré — NeTTIT 2026).
- Tests : « Lin Daiyu » vs « de Lin Daiyu » (passe), « Secte » vs « respect » (échoue),
  forme fléchie en `inflectable`.
- Critère : plus de faux positif de sous-chaîne sur les smoke tests existants.

**C1.6 Matrice d'appel automatique** *(B4)*
- `prepass/map.py` : enrichir le schéma d'extraction d'un champ `address_forms`
  (`{from, to, form, evidence, revealed_at}`) ; `prepass/reduce.py` : persistance dans
  `address_matrix` (append-only, versionné, `auteur="prepass"`).
- La webui pourra ensuite proposer des corrections humaines (`auteur="human"`).
- Tests : extraction stub → règles écrites ; check `tu/vous` de l'audit actif sur l'œuvre de test.

### C2 — Qualité de traduction (P1)

**C2.1 Juge multi-pass agrégé + calibration** *(A1)*
- `qa/judge.py` : N passes (défaut 3, configurable) avec températures/amorces distinctes,
  agrégation (majorité des issues, score médian), mode « renforcé » (10 passes) réservé aux
  segments à enjeu. Modèles épinglés dans la provenance (dérive de version constatée).
- `evaluation/calibration.py` : petit jeu annoté humainement (≥ 30 segments) → mesure de
  l'accord juge/humain, seuils de `confidence` recalibrés (`routing.CONFIDENCE_THRESHOLD`).
- Tests : stabilité de l'agrégation sur jugements stubs divergents ; clé d'idempotence par passe.

**C2.2 Routage adaptatif par difficulté** *(C1, B3)*
- `translation/pipeline._translate_chapter` : les `risk_segments` du pré-passe (consommés enfin,
  avec `relations` injectées dans le prompt de traduction — *B3*) et les segments `poem`/
  `system` déclenchent un effort de raisonnement supérieur ou le modèle fort
  (paramètre `reasoning_effort`/modèle par appel ; l'identifiant effectif entre dans les clés —
  invariant 6 respecté).
- Prompt `translate.md` : placeholders pour le bloc `risks`/`relations`.
- Tests : segment à risque → requête avec effort élevé (inspection du body stub) ; clé différente
  de la passe basse.

**C2.3 Détection d'omission (ratio nul-aligné)** *(A4)*
- `qa/deterministic.py` : contrôle complémentaire par chapitre/fenêtre — ratio de longueur
  segment à segment agrégé (médiane + outliers), signalement sous-traduction/sur-traduction
  (bornes calibrées par paire dans `languages.py`).
- Seuil de routage : omission suspecte → `repair` ciblé (déjà branché sur la boucle existante).
- Tests : omission simulée (segment vidé) → échec du contrôle ; traduction conforme → passage.

**C2.4 Bench stratifié + contamination** *(A3)*
- `evaluation/bench.py` : échantillon stratifié par type de segment (dialogues, action, poésie,
  lore dense) au lieu du bloc contigu ; sondes de contamination : substitution d'entités
  (chute de qualité cohérente = mémorisation) + score de reconstruction des noms masqués ;
  exigence d'au moins une œuvre peu diffusée en témoin (protocole `AGENTS.md`).
- Sortie : rapport bench incluant strates, sondes, et avertissement si témoin contaminé.

### C3 — SOTA avancé (P2)

**C3.1 Raffinement ancré source, ciblé** *(C2)*
- `translation/refine.py` : après la passe forte, 1 tour de raffinement unique sur les segments
  à risque uniquement (source + traduction candidate + analyse de scène), politique d'édition
  conservative (petites corrections localisées, rejet des fuites de source et suppressions) —
  jamais de réécriture systématique (invariant 4).
- Comparaison A/B sur le banc d'essai avant activation par défaut.

**C3.2 Exemplaires de style** *(C4)*
- `context/assembler.py` : bloc 4bis — 2–3 paires source→cible déjà finalisées (registre le plus
  proche, sélection déterministe par type de segment + score de similarité de registre), tirées
  des traductions `accepted` du même ouvrage. Entrer dans le `context_hash` (IDs + versions).

**C3.3 Métriques littéraires dans le bench** *(A2, A5)*
- Ajouter : score de littéralité/diversité (similarité syntaxique source/cible style FastKASSIM),
  métrique QA-based (questions/réponses sur l'information clé, type TREQA), relevés distincts
  du MQM. Protocole humain : BWS/ESA plutôt que MQM seul (`AGENTS.md` §évaluation).

**C3.4 Enrichissement continu des fiches** *(D3)*
- Activité légère en fin d'arc : extraction des nouveaux faits sur l'arc traduit →
  `character_facts` append-only (`revealed_at_chapter` correct) ; alimente les arcs suivants.

### Tests transversaux (chaque jalon)

- Invariants : déterminisme du contexte assemblé, invalidation par hash, idempotence des re-runs,
  typographie (non touchée par ce plan) — les suites existantes (179 tests) doivent rester vertes.
- `mypy strict` + `ruff` clean ; toute clé d'idempotence reste calculée sur IDs/versions.
- `docs/CHECKLIST.md` : ajouter la section **C1–C3** à cocher tâche par tâche.

---

## 7. Arbitrage avec la webui

`docs/plan-webui.md` (W1–W5) reste valide, mais trois tâches P0 changent ce que la webui
affichera : alias fusionnés (éditeur de bible), résumés d'arc (vue pipeline), matrice d'appel
remplie (écrans de retouche). **Ordre recommandé** : C1.1, C1.2, C1.6 (et C1.3–C1.5 en parallèle)
puis figer les écrans webui (W3 éditeur de bible), puis C2. Les phases webui W1/W2 (socle,
pilotage) peuvent démarrer dès maintenant sans dépendre de C1.

## 8. Risques du plan de correction

- C1.1 (fusion d'alias) peut fusionner des homonymes → validation LLM + garde-fous de fréquence
  et de chapitre, réversibilité par nouvelle version d'alias.
- C1.2/C1.3 changent le `context_hash` (bloc ARC, config de modèle tarifée hors clé) →
  re-traduction massive ponctuelle ; à planifier avant un run long, pas pendant.
- C2.1 multiplie le coût du juge par N → mode renforcé réservé aux segments à enjeu, QE de
  triage (C3) pour limiter le volume audité.
