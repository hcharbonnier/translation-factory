# Checklist de correction — audit SOTA (`docs/rapport-audit-sota.md`)

Suivi opérationnel du plan de correction C1–C3 du rapport d'audit du 18/10/2026.
Convention (identique à `docs/CHECKLIST.md`) : `- [ ]` à faire · `- [x]` fait · `- [~]` en cours
· `- [!]` bloqué (ajouter la raison). À mettre à jour à chaque tâche terminée, avec la date.
Chaque tâche renvoie à l'écart du rapport (§4) qu'elle corrige.

Rappel : les invariants d'`AGENTS.md` l'emportent — clés d'idempotence/invalidation sur IDs et
versions uniquement (invariant 1/6), bible append-only (invariant 2), journalisation de chaque
appel LLM (invariant 9). Toute suite existante doit rester verte à chaque étape
(compter `uv run --no-sync pytest -q`).

> **Reprise (18/10/2026)** : contexte complet pour un agent à contexte vierge dans
> `STATUS_AUDIT.md` (état d'avancement, conception C2.2, pièges d'outillage,
> commandes de validation). État courant : ≥ 430 tests verts (compter
> `uv run --no-sync pytest -q`), mypy strict + ruff clean.

## Transversal (à chaque jalon)

- [x] `uv run --no-sync pytest -q` vert · `mypy` strict clean · `ruff check src tests` clean
      — ≥ 430 tests verts (compter `uv run --no-sync pytest -q`), 18/10/2026
      (C1 + F.1–F.3 + C2.1–C2.4 terminés)
- [x] Clés d'idempotence et `context_hash` toujours calculés sur IDs/versions (vérif. diff,
      18/10/2026) : `translation_key`/`translation_row_key`/`repair_key`/`judge_key`/
      `scene_key`/`_map_key`/`_context_hash`/`_inputs_digest` sur IDs + versions + specs de
      rôles ; les empreintes de contenu (`_translations_digest`, `_issues_digest`,
      `source_hash`) servent d'identifiants de version de données, jamais de texte brut
      dans la clé ; exception assumée (C1.1) : `reduce-alias`/`reduce-type` sont clés sur
      les formes compactes **avant** création des entités (l'identité des variantes non
      fusionnées n'existe pas encore) — `entity_id` en dérive ensuite
- [x] **Multilingue** : aucune règle linguistique codée en dur hors `factory/languages.py` ;
      toute nouvelle heuristique est pilotée par `LanguageProfile` et testée sur ≥ 2 langues
      (C1.1 : fusion par contenance toujours validée par LLM ; C1.5 : `TermRules` par profil
      cible ; C1.6 : étiquettes T-V canoniques ; C2.4 : pseudonymes, trou de masquage et
      prompts de sonde pilotés par les profils, testés sur zh-s→fr / en→fr / en→zh-s)
      — 18/10/2026
- [ ] `docs/CHECKLIST.md` mis à jour en fin de jalon (référence à ce rapport)

## C1 — Corrections bloquantes (P0)

### C1.1 Résolution d'alias et fusion d'entités *(écart B2)*

> **Contrainte multilingue** : l'outil traduit de toute langue vers toute langue.
> Une règle « la forme courte est un affixe de la forme longue » (`黛玉` ⊂ `林黛玉`)
> est fausse en d'autres langues (`Han` ⊂ `Hannah`). Seule la **variante
> orthographique** (même forme après normalisation casse/espaces/apostrophes) fusionne
> par règle ; **toute fusion par contenance passe par la validation LLM** (rôle
> `analyst`), quelle que soit la paire de langues.

- [x] `prepass/reduce.py` : candidats de fusion par contenance (`variant_candidates`), regroupement
      exact préservé (variante orthographique = règle, clé compacte casse/espaces/apostrophes) — 18/10/2026
- [x] Validation LLM systématique des fusions par contenance (`resolve_variants`, rôle `analyst`,
      schéma `AliasResolution`, idempotent sur `(work, paire, prompt_version, model)`, plafond
      `_MAX_VARIANT_VALIDATIONS`) — 18/10/2026
- [x] `persist_entities` : stockage de **toutes** les formes d'alias dans `aliases` (une ligne par
      surface du groupe) — 18/10/2026
- [x] Vérif. `AliasIndex` Aho-Corasick : les variantes fusionnées matchent la même entité — 18/10/2026
- [x] Stabilité : `entity_id` dérivé de la **clé compacte** (orthographe affichée évolutive sans
      cascade d'invalidation) ; `TermDecision` préservées ; faits rattachés par variante
      (`persist_facts` reçoit les entités résolues — corrige l'écart F « faits orphelins ») — 18/10/2026
- [x] Tests : `林黛玉`/`黛玉` → 1 entité · `Han`/`Hannah` → 2 entités (LLM dit non) ·
      variante orthographique sans LLM (`never_called`) · idempotence par paire ·
      alias multi-formes persistés · faits rattachés à l'entité fusionnée — 18/10/2026
- [x] **Critère** : 0 entité dupliquée par variante, alias multi-formes détectés par l'index,
      aucune fusion automatique non validée — 18/10/2026

### C1.2 Résumés d'arc et d'œuvre *(écart D1)*

- [x] Nouveau `prepass/summaries.py` : map-reduce des résumés de chapitre → `summaries`
      `scope="arc"` (`ref_id = {work_id}.a{index:02d}`) et `scope="work"` (append-only,
      versionnés, réduction hiérarchique par lots de `CHUNK`) — 18/10/2026
- [x] Branchement dans `prepass/pipeline.run_prepass` (étape 2, rôle `analyst`) — 18/10/2026
- [x] Correction du consommateur `translation/pipeline._arc_summary` : l'arc est résolu
      depuis l'œuvre réelle (l'ancienne reconstruction sans arcs laissait le bloc ARC
      **toujours vide**) ; `audit/invalidation` lit la même ref — 18/10/2026
- [x] Idempotence : clé sur (refs + versions) des entrées — un résumé de chapitre
      corrigé re-déclenche la réduction de son arc, un texte inchangé ne crée pas de
      version — 18/10/2026
- [x] Tests : 1 résumé par arc · résumé d'œuvre (repli chapitre sans arc) · idempotence ·
      nouvelle version sur entrée changée · réduction hiérarchique au-delà de `CHUNK` ·
      aucun appel LLM sans entrée · scopes `{chapter, arc, work}` dans les intégrations
      pré-passe — 18/10/2026
- [x] **Critère** : `bible.summaries` ≥ 1 résumé par arc, bloc ARC de `assemble_context`
      renseigné (349 tests verts) — 18/10/2026

### C1.3 Coûts réels et budget *(écart E1)*

- [x] `models.yaml` : section `pricing` (USD/MTok entrées/sorties par modèle) — 18/10/2026
- [x] `llm/gateway.estimate_cost` : calcul depuis le tarif (`ModelPrice`), remise batch ×0.5
      conservée ; 0.0 + warning si modèle non tarifé — 18/10/2026
- [x] Vérif. chaîne `Budget.check/status` : paliers `pause` 90 % / `stop` 100 % testés — 18/10/2026
- [x] `evaluation/bench.py` : extrapolation sur `cost_usd` désormais réel (aucun changement
      requis, la chaîne consomme déjà le coût journalisé) — 18/10/2026
- [x] Tests : coût calculé · remise batch · warning modèle inconnu · paliers pause/stop ·
      tarification invalide refusée — 18/10/2026
- [x] **Critère** : `translate-factory cost` affiche un coût non nul dès qu'un tarif est
      configuré (coût journalisé réel dans `llm_calls`) — 18/10/2026

### C1.4 Journalisation des échecs LLM *(écart E2)*

- [x] `llm/gateway._complete` : ligne `llm_calls` `status="error"` à chaque tentative échouée
      (retries et replis inclus) — 18/10/2026
- [x] `llm/batch._record_response` : idem pour les lignes en échec (`_log_failure`) — 18/10/2026
- [x] Garde-fou : seules les clés `status="ok"` restent éligibles au cache (`find_llm_call`
      préfère la ligne `ok`) ; reprise = re-soumission des échecs uniquement — 18/10/2026
- [x] Tests : retry → 2 lignes (1 error, 1 ok) · échec re-soumis (jamais cache) ·
      succès repris du cache malgré une ligne d'erreur partageant la clé — 18/10/2026
- [x] **Critère** : provenance complète dans `llm_calls` sur un run avec échec simulé — 18/10/2026

### C1.5 Vérification mécanique des termes (flexion) *(écart B1)*

> **Contrainte multilingue** : frontières de mots et flexions sont fournies par le
> profil de **langue cible** (`LanguageProfile.term_rules`) — cible CJK : sous-chaîne
> normalisée sans frontières ; fr : pluriels ; en : pluriel simple. Aucune règle
> codée en dur par paire de langues.

- [x] Nouveau `qa/term_check.py` : correspondance `exact | inflectable | preferred`
      (frontières de mots + flexions par profil cible, repli diacritiques/séparateurs
      en `preferred`, mode par type d'entité `mode_for`) — 18/10/2026
- [x] `languages.TermRules` par profil (`zh-s`/`zh-t`/`ja` sans frontières ni flexion,
      `fr` pluriels s/x/es/e, `en` pluriel simple, `other` défaut) — 18/10/2026
- [x] Signalement des insertions parasites (`find_stray_forms` : noyau résiduel hors de
      la forme décidée, couvert par les autres formes décidées) — 18/10/2026
- [x] Remplacement du substring dans `qa/deterministic.check_names` et
      `audit/arc_audit.check_term_variants` (+ `target_language` propagé depuis
      `run_deterministic_checks` / `audit_work`) — 18/10/2026
- [x] Tests : « Lin Daiyu » vs « de Lin Daiyu » (passe) · « Secte » vs « respect » (échoue) ·
      « Art » vs « partager » / « parted » (échoue) · forme fléchie `inflectable` fr/en ·
      cible CJK sans frontières · `preferred` (accents, traits d'union) · parasites — 18/10/2026
- [x] **Critère** : 0 faux positif de sous-chaîne sur les smoke tests existants (336 tests
      verts, suites QA/audit inchangées) — 18/10/2026

### C1.6 Matrice d'appel automatique *(écart B4)*

> **Contrainte multilingue** : `form` porte l'étiquette canonique de la distinction T-V
> (`tu` = informel, `vous` = formel — terme de linguistique standard) ; les marqueurs de
> surface (`PolitenessRules.markers`) appartiennent au profil de **langue cible**.

- [x] `models/prepass.py` : champ `address_forms` dans le schéma d'extraction
      (`{subject, object, form, evidence}` ; la borne de chapitre est dérivée du map,
      pas demandée au LLM) — 18/10/2026
- [x] `prompts/v2/extract.json` + `map.build_system_prompt` : extraction des formes d'appel — 18/10/2026
- [x] `prepass/reduce.persist_address_rules` : persistance dans `address_matrix`
      (append-only, `auteur="prepass"`, rattachement par variante comme les faits,
      plages versionnées sur changement de forme, idempotent) — 18/10/2026
- [x] `address_matrix.auteur` (ORM + domaine + migration `0005_address_author`) pour la
      future édition webui (`auteur="human"`) — 18/10/2026
- [x] Tests : extraction stub → règles écrites (couple, forme, borne, auteur) · surnom
      rattaché à l'entité fusionnée · changement tu→vous = 2 versions bornées · idempotence ·
      formes inconnues/couple reflexif ignorés · check `tu/vous` de l'audit actif sur les
      règles extraites — 18/10/2026
- [x] **Critère** : matrice remplie automatiquement, éditable ensuite par la webui — 18/10/2026

## C2 — Qualité de traduction (P1)

### C2.1 Juge multi-pass agrégé + calibration *(écart A1)*

- [x] `qa/judge.py` : N passes (défaut 3, configurable via `Settings.judge_passes` /
      `judge_passes_reinforced`), amorces distinctes (angle d'inspection tournant),
      agrégation (majorité stricte des issues — vote sur
      `segment_id/category/severity`, score médian) ; mode renforcé (10 passes) sur
      les fenêtres à enjeu (signal de difficulté C2.2 ou `scene.risk_segments`) —
      18/10/2026
- [x] Modèles épinglés dans la provenance : `JudgePass` par passe (spec effectif +
      clé + confiance) persisté dans `qa_results.checks`, spec du juge dans
      `judge_model` + `llm_calls` (invariant 9) — 18/10/2026
- [x] `evaluation/calibration.py` : `load_annotations` (JSONL enrichi : `checks` =
      contrôles déterministes du segment, transmis à `routing.route` — la calibration
      reproduit la règle opérationnelle complète, pas la seule règle du juge),
      `agreement` (exactitude + kappa de Cohen — `indéfini` (`None`) si classe unique
      — + matrice de confusion), `suggest_confidence_threshold` (balayage maximisant le
      kappa), `format_report` ; `MIN_ANNOTATED = 30` imposé ;
      recalibrage **manuel** (`routing.CONFIDENCE_THRESHOLD` paramétrable dans
      `route`) + CLI `factory calibrate <jeu.jsonl>` — 18/10/2026
- [x] Tests : agrégation stable sur jugements stubs divergents (majorité, description
      de la 1re passe, médiane) · clé d'idempotence par passe · passes réelles avec
      provenance · calibration (kappa calculé à la main, kappa indéfini sur classe
      unique, échec déterministe → `repair` quel que soit le seuil, seuil suggéré +
      tie-break exact, JSONL avec/sans `checks`, garde 30 segments) — 18/10/2026
- [ ] **Critère** : accord juge/humain mesuré et documenté — outil prêt
      (`factory calibrate`), reste la mesure sur un jeu annoté en aveugle
      (≥ 30 segments, œuvre témoin peu diffusée) : étape opérateur

### C2.2 Routage adaptatif par difficulté *(écart C1, consommation B3)*

> **Statut 18/10/2026** : **terminé**. Design + implémentation documentés dans
> `STATUS_AUDIT.md` §3 (signal de difficulté, escalade d'effort, tables
> `entity_relations`/`segment_risks`, refs dans `_context_hash`).

- [x] `translation/pipeline._translate_chapter` : `risk_segments` (pré-passe, enfin consommés) +
      segments `poem`/`system` → escalade d'effort du rôle `translator`
      (`escalate_effort` : None/low/mid → `high`, `high` → `xhigh`, `thinking: false`
      = kill-switch) — spec effectif dans les clés + `context_hash` ; override
      `reasoning_effort` par appel dans `gateway.complete` — 18/10/2026
- [x] Injection des `relations` + `risks` dans le prompt de traduction : tables
      `entity_relations`/`segment_risks` (migration 0006, append-only, versions 1..n),
      persistées par `reduce.persist_relations`/`persist_risks`, chargées par
      `load_bible`, rendues dans le bloc `REPÈRES DE TRADUCTION` (bloc entités,
      donc aussi visible par la réparation) — 18/10/2026
- [x] Identifiant effectif (modèle + effort) dans les clés d'idempotence (invariant 6) :
      `translation_key`/`translation_row_key`/`repair_key` + refs relation
      (subject, object, version) et risque (segment_id, version) dans `_context_hash`
      **et** `_recompute_hash` (mêmes entrées — sinon invalidation de masse) — 18/10/2026
- [x] Tests : segment à risque → body de requête à effort élevé (stub) · clé ≠ passe
      basse · escalade réparation seule sur `scene.risk_segments` · pas de stale
      fantôme sur fenêtre dure · persistance/idempotence des relations et risques —
      18/10/2026
- [x] **Critère** : les risques extraits par le pré-passe influencent réellement la
      traduction (effort élevé sur la fenêtre concernée, spec escaladé dans les clés)
      — ≥ 430 tests verts (compter `uv run --no-sync pytest -q`), 18/10/2026

### C2.3 Détection d'omission (ratio nul-aligné) *(écart A4)*

- [x] Nouveau `qa/omission.py` : contrôle `omission` — ratio cible/source par segment comparé
      à la **médiane de la fenêtre** (SEGALE, EMNLP 2025), baseline auto-calibrée (aucune
      table par paire de langues — multilingue), garde-fous anti-bruit (source ≥ 20 car.,
      écart relatif **et** absolu) — 18/10/2026
- [x] Branchement dans `run_deterministic_checks` (le routage `repair` existant s'applique :
      tout contrôle déterministe en échec → réparation ciblée) — 18/10/2026
- [x] Tests : omission détectée (segment court, cible vide) · fenêtre homogène · sources
      courtes ignorées · garde d'écart absolu · fenêtre d'un segment — 18/10/2026
- [x] **Critère** : omission simulée systématiquement détectée (suite verte) — 18/10/2026

### C2.4 Bench stratifié + contamination *(écart A3)*

- [x] `evaluation/bench.py` : échantillon stratifié par type de segment (dialogues, action,
      poésie, système, lore dense — `segment_stratum`/`sample_stratified`) : **fenêtre
      contiguë** de chapitres (continuité narrative : résumé précédent, dernières lignes
      traduites) choisie pour couvrir les quotas de strates (`_alloc_quotas`, plus fort
      reste), déterministe — arbitrage continuité/couverture documenté — 18/10/2026
- [x] Sondes réparties par tourniquet sur les chapitres (`_probe_segments` : un segment par
      chapitre et par tour, strates rares d'abord) — pas de biais « premiers segments » —
      18/10/2026
- [x] Sondes de contamination (`evaluation/contamination.py`) : substitution d'entités
      (pseudonymes déterministes par entité, **pilotés par le profil de langue source**
      `languages.pseudonyms_for`, chute de confiance du juge = mémorisation) +
      reconstruction des noms masqués (trou = `name_mask` du profil source, traduction
      sans contexte de bible, score = fraction de `target_form` décidés réapparaissant
      sous masque) ; prompts de sonde pilotés par les profils, langue de sortie déclarée
      (convention v3) ; clés d'idempotence sur IDs de segment + versions (invariant 1),
      jamais sur `source_hash` — 18/10/2026
- [x] Coût des sondes **isolé du pilote** : stats LLM arrêtées avant les sondes,
      `probe_cost_usd`/`probe_llm_calls` rapportés à part (`BenchResult.summary`) —
      jamais dans `cost_usd` ni dans `est_cost_usd`/`est_llm_calls` ; `duration_s`
      couvre exactement ce que mesure `cost_usd` — 18/10/2026
- [x] Exigence témoin : `is_witness` (CLI `factory bench --witness`), avertissement
      **TÉMOIN CONTAMINÉ** si les sondes déclenchent sur le témoin, avertissement si
      l'œuvre n'est pas déclarée témoin (protocole `AGENTS.md`) — 18/10/2026
- [x] Rapport bench : strates, sondes, avertissements (`BenchResult.summary`) + tests du
      flux `run_bench` complet avec passerelle stub (câblage des sondes, arithmétique
      d'extrapolation, `warnings`, `summary`) — 18/10/2026
- [ ] **Critère** : banc d'essai stratifié exécuté, coût/durée extrapolés sur tarifs réels
      (C1.3) — outil prêt, reste l'exécution du pilote (100 chapitres) : étape opérateur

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

- [x] `prepass/reduce.persist_facts` : rattachement des faits par variante normalisée
      (`_compact` → entité canonique) — corrigé avec C1.1, les faits orphelins rejoignent
      l'entité fusionnée — 18/10/2026
- [x] `ingestion/arcs.py` : application de `MAX_ARC_SIZE` aux arcs à frontières naturelles
      (un span > 100 chapitres est découpé en tranches de `default_size`) — 18/10/2026
- [x] `tests/unit/test_review.py` : couverture du flux judge/council (accord sans conseil,
      désaccord → conseil → correction append-only idempotente, collisions résiduelles) — 18/10/2026
- [x] Symétrie batch/sync : tool-calling (`tools` + `tool_choice`, plus de
      `response_format: json_object` pour les schémas), extracteur de messages partagé
      (`adapter.message_content` : tool_calls → content → reasoning), chaîne principal →
      repli et `max_attempts` par modèle comme le sync — 18/10/2026
- [x] `_freeze` : journal **append-only** des manifests de run (une ligne par manifeste
      distinct, identifiée `run_id#n` ; jamais d'écrasement) + `bible_version` **calculée**
      (max des versions de décisions et du guide, même notion que `load_bible`) — 18/10/2026
- [x] Prompts : **langue de sortie déclarée** dans les templates v3 (scene/translate/
      judge/repair/extract) et les prompts Python (pré-passe map/style/review/council,
      sondes de contamination `evaluation/contamination.py`), libellés interpolés depuis
      les profils de langue ; prompts versionnés **v3** (le changement de
      `prompts_version` invalide les clés — invariant 6) — 18/10/2026
- [x] Migration `0007_llm_call_bible_version` : `llm_calls.bible_version` (version de
      bible effective par appel, provenance — invariant 9) — 18/10/2026

## Ordre recommandé (arbitrage webui, rapport §7)

1. **C1.1 → C1.2 → C1.6** (et C1.3–C1.5 en parallèle) — changent les écrans de la webui
   (alias fusionnés, résumés d'arc, matrice d'appel).
2. Figer les écrans webui W3 (éditeur de bible) — voir `docs/plan-webui.md`.
3. **C2** puis **C3**. Les phases webui W1/W2 peuvent démarrer immédiatement.

> **À surveiller** : C1.2 et tout changement de config de modèle modifient le `context_hash`
> → re-traduction massive ponctuelle ; à planifier avant un run long, pas pendant (rapport §8).
