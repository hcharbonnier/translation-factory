# Checklist de correction — audit SOTA (`docs/rapport-audit-sota.md`)

Suivi opérationnel du plan de correction C1–C3 du rapport d'audit du 18/10/2026.
Convention (identique à `docs/CHECKLIST.md`) : `- [ ]` à faire · `- [x]` fait · `- [~]` en cours
· `- [!]` bloqué (ajouter la raison). À mettre à jour à chaque tâche terminée, avec la date.
Chaque tâche renvoie à l'écart du rapport (§4) qu'elle corrige.

Rappel : les invariants d'`AGENTS.md` l'emportent — clés d'idempotence/invalidation sur IDs et
versions uniquement (invariant 1/6), bible append-only (invariant 2), journalisation de chaque
appel LLM (invariant 9). Toute suite existante (179 tests) doit rester verte à chaque étape.

## Transversal (à chaque jalon)

- [ ] `uv run --no-sync pytest -q` vert · `mypy` strict clean · `ruff check src tests` clean
- [ ] Clés d'idempotence et `context_hash` toujours calculés sur IDs/versions (vérif. diff)
- [ ] `docs/CHECKLIST.md` mis à jour en fin de jalon (référence à ce rapport)

## C1 — Corrections bloquantes (P0)

### C1.1 Résolution d'alias et fusion d'entités *(écart B2)*

- [ ] `prepass/reduce.py` : regroupement des variantes d'alias → entité canonique (règles
      d'abord : préfixe/suffixe de noms, titres)
- [ ] Validation LLM des cas ambigus (rôle `analyst`, schéma `AliasResolution`, idempotent sur
      `(work, form, prompt_version, model)`)
- [ ] `persist_entities` : stockage de **toutes** les formes d'alias dans `aliases`
      (aujourd'hui : 1 alias = forme canonique uniquement)
- [ ] Vérif. `AliasIndex` Aho-Corasick : matching des variantes (`黛玉` détecté dans la fenêtre)
- [ ] Stabilité : pas de remontée d'ID d'entité existante ; `TermDecision` préservées
- [ ] Tests : `林黛玉`/`黛玉` → 1 entité · idempotence · homonymes distincts non fusionnés
- [ ] **Critère** : smoke test 2 chapitres — 0 entité dupliquée par variante, alias multi-formes détectés

### C1.2 Résumés d'arc et d'œuvre *(écart D1)*

- [ ] `prepass/pipeline.py` : map-reduce des résumés de chapitre → `summaries` `scope="arc"`
      (`ref_id = {work_id}.a{index:02d}`) et `scope="work"` (append-only, versionnés)
- [ ] Vérif. consommateurs : `translation/pipeline._arc_summary`, `audit/invalidation`
      lisent désormais un résumé réel (bloc ARC de `assemble_context` non vide)
- [ ] Test : les 2 scopes existent après pré-passe · bloc ARC renseigné dans l'assembler
- [ ] **Critère** : `bible.summaries` ≥ 1 résumé par arc sur l'œuvre de test

### C1.3 Coûts réels et budget *(écart E1)*

- [ ] `models.yaml` : tarifs entrée/sortie par modèle (remise batch ×0.5 conservée)
- [ ] `llm/gateway.estimate_cost` : calcul depuis la table de tarifs (0.0 + warning si modèle
      inconnu — ne casse pas les stubs de test)
- [ ] Vérif. chaîne `Budget.check/status` : paliers pause 90 % / stop 100 % réellement actifs
- [ ] `evaluation/bench.py` : extrapolation coût sur tarifs réels
- [ ] Tests : coût calculé · palier `pause`/`stop` atteint avec tarif stub
- [ ] **Critère** : `translate-factory cost` affiche un coût non nul sur run stub avec tarifs

### C1.4 Journalisation des échecs LLM *(écart E2)*

- [ ] `llm/gateway._call_model` : ligne `llm_calls` `status="error"` à chaque tentative échouée
      (retries et fallback inclus)
- [ ] `llm/batch.py` : idem pour les lignes en échec
- [ ] Garde-fou : seules les clés `status="ok"` restent éligibles au cache ; reprise = re-soumission
      des échecs uniquement
- [ ] Test : retry → 2 lignes (1 error, 1 ok) · pas de doublon d'appel réussi
- [ ] **Critère** : provenance complète dans `llm_calls` sur un run avec échec simulé

### C1.5 Vérification mécanique des termes (flexion) *(écart B1)*

- [ ] Nouveau `qa/term_check.py` : correspondance `exact | inflectable | preferred`
      (flexion, casse/espaces comme aujourd'hui, signalement des insertions parasites)
- [ ] Remplacement du substring dans `qa/deterministic.check_names` et
      `audit/arc_audit.check_term_variants`
- [ ] Tests : « Lin Daiyu » vs « de Lin Daiyu » (passe) · « Secte » vs « respect » (échoue) ·
      forme fléchie `inflectable`
- [ ] **Critère** : 0 faux positif de sous-chaîne sur les smoke tests existants

### C1.6 Matrice d'appel automatique *(écart B4)*

- [ ] `prepass/map.py` : champ `address_forms` dans le schéma d'extraction
      (`{from, to, form, evidence, revealed_at}`)
- [ ] `prepass/reduce.py` : persistance dans `address_matrix` (append-only, `auteur="prepass"`)
- [ ] Tests : extraction stub → règles écrites · check `tu/vous` de l'audit actif
- [ ] **Critère** : matrice remplie automatiquement, éditable ensuite par la webui (`auteur="human"`)

## C2 — Qualité de traduction (P1)

### C2.1 Juge multi-pass agrégé + calibration *(écart A1)*

- [ ] `qa/judge.py` : N passes (défaut 3, configurable), amorces distinctes, agrégation
      (majorité des issues, score médian) ; mode renforcé (10 passes) pour segments à enjeu
- [ ] Modèles épinglés dans la provenance (dérive de version fournisseur)
- [ ] `evaluation/calibration.py` : jeu annoté humain ≥ 30 segments → accord juge/humain,
      recalibrage de `routing.CONFIDENCE_THRESHOLD`
- [ ] Tests : agrégation stable sur jugements stubs divergents · clé d'idempotence par passe
- [ ] **Critère** : accord juge/humain mesuré et documenté

### C2.2 Routage adaptatif par difficulté *(écart C1, consommation B3)*

- [ ] `translation/pipeline._translate_chapter` : `risk_segments` (pré-passe, enfin consommés) +
      segments `poem`/`system` → effort de raisonnement supérieur ou modèle fort
- [ ] Injection des `relations` + `risks` dans le prompt de traduction (placeholders
      `translate.md`)
- [ ] Identifiant effectif (modèle + effort) dans les clés d'idempotence (invariant 6)
- [ ] Tests : segment à risque → body de requête à effort élevé (stub) · clé ≠ passe basse
- [ ] **Critère** : les risques extraits par le pré-passe influencent réellement la traduction

### C2.3 Détection d'omission (ratio nul-aligné) *(écart A4)*

- [ ] `qa/deterministic.py` : contrôle agrégé par fenêtre/chapitre (médiane + outliers de ratio
      de longueur), bornes calibrées par paire dans `languages.py`
- [ ] Routage : omission suspecte → `repair` ciblé (boucle existante)
- [ ] Tests : segment vidé → échec du contrôle · traduction conforme → passage
- [ ] **Critère** : omission simulée systématiquement détectée

### C2.4 Bench stratifié + contamination *(écart A3)*

- [ ] `evaluation/bench.py` : échantillon stratifié par type de segment (dialogues, action,
      poésie, lore dense) — remplace le bloc contigu `_sample_work`
- [ ] Sondes de contamination : substitution d'entités (chute cohérente = mémorisation) +
      reconstruction des noms masqués
- [ ] Exigence témoin : au moins une œuvre peu diffusée (protocole `AGENTS.md`)
- [ ] Rapport bench : strates, sondes, avertissement si témoin contaminé
- [ ] **Critère** : banc d'essai stratifié exécuté, coût/durée extrapolés sur tarifs réels (C1.3)

## C3 — SOTA avancé (P2)

### C3.1 Raffinement ancré source, ciblé *(écart C2)*

- [ ] `translation/refine.py` : 1 tour unique sur segments à risque seulement (source +
      candidate + analyse de scène), éditions localisées conservatrices (rejet fuites de source
      et suppressions) — jamais de réécriture systématique (invariant 4)
- [ ] Comparaison A/B sur banc d'essai avant activation par défaut
- [ ] **Critère** : gain mesuré sur les strates à risque, aucun écart de qualité ailleurs

### C3.2 Exemplaires de style *(écart C4)*

- [ ] `context/assembler.py` : bloc d'exemplaires (2–3 paires source→cible `accepted` du même
      ouvrage, sélection déterministe par type de segment + registre)
- [ ] Entrée dans le `context_hash` (IDs + versions uniquement)
- [ ] **Critère** : dérive stylistique mesurée réduite sur échantillons relus (comparaison)

### C3.3 Métriques littéraires dans le bench *(écart A2, A5)*

- [ ] Score littéralité/diversité (similarité syntaxique source/cible, type FastKASSIM)
- [ ] Métrique QA-based (questions/réponses sur l'information clé, type TREQA)
- [ ] Relevés distincts du MQM ; protocole humain BWS/ESA plutôt que MQM seul
- [ ] **Critère** : le bench rapporte littéralité/diversité + QA-based en plus du MQM

### C3.4 Enrichissement continu des fiches *(écart D3)*

- [ ] Activité légère en fin d'arc : nouveaux faits → `character_facts` append-only
      (`revealed_at_chapter` correct)
- [ ] Alimentation des arcs suivants par l'assembler (fiches à date préservées)
- [ ] **Critère** : les fiches s'enrichissent après chaque arc sans divulguer le futur

## Correctifs mineurs (au fil des jalons C1–C2)

- [ ] `prepass/reduce.persist_facts` : hachage de `fact.entity` sur la forme **normalisée**
      (aujourd'hui brute → faits orphelins perdus par `load_bible`) *(écart F)*
- [ ] Symétrie batch/sync : tool-calling, fallback et retries équivalents dans `llm/batch.py` *(F)*
- [ ] `_freeze` : journal append-only des runs (aujourd'hui upsert, `bible_version` = 1) *(F)*
- [ ] Prompts : neutralisation du français codé en dur (placeholders par profil de langue) *(F)*
- [ ] `ingestion/arcs.py` : application de `MAX_ARC_SIZE` aux arcs à frontières naturelles *(F)*
- [ ] `tests/unit/test_review.py` : couverture du flux judge/council (aujourd'hui seulement
      `detect_collisions`) *(F)*

## Ordre recommandé (arbitrage webui, rapport §7)

1. **C1.1 → C1.2 → C1.6** (et C1.3–C1.5 en parallèle) — changent les écrans de la webui
   (alias fusionnés, résumés d'arc, matrice d'appel).
2. Figer les écrans webui W3 (éditeur de bible) — voir `docs/plan-webui.md`.
3. **C2** puis **C3**. Les phases webui W1/W2 peuvent démarrer immédiatement.

> **À surveiller** : C1.2 et tout changement de config de modèle modifient le `context_hash`
> → re-traduction massive ponctuelle ; à planifier avant un run long, pas pendant (rapport §8).
