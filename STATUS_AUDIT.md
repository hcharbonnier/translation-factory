# STATUS — Audit SOTA (corrections C1–C3) — 18/10/2026

Fichier de reprise pour un agent à contexte vierge. **Source de vérité des tâches :
`docs/CHECKLIST-sota.md`** (cases cochées/datées). Ce fichier porte le contexte,
les décisions et les pièges pour reprendre sans re-explorer.

---

## 1. Objectif et contraintes

Implémenter les corrections du rapport d'audit `docs/rapport-audit-sota.md`
(écarts A–F vs l'état de l'art 2026) dans le pipeline `translation-factory`.

Contraintes permanentes (AGENTS.md, ne jamais violer) :
- **Invariants 1–9** : IDs stables, bible append-only, contexte déterministe,
  invalidation par hash, journalisation de chaque appel LLM, clés d'idempotence
  sur IDs/versions **jamais sur du texte brut**.
- **Multilingue** : l'outil traduit de toute langue vers toute langue (zh→fr est
  un cas parmi d'autres). Aucune règle linguistique hors `factory/languages.py`
  (`LanguageProfile`, `TermRules`) ; toute heuristique testée sur ≥ 2 langues
  (couverture par heuristique : `docs/CHECKLIST-sota.md`, section « Transversal »).
- Validation à chaque étape : `uv run --no-sync pytest -q` · `uv run --no-sync mypy`
  · `uv run --no-sync ruff check src tests` — tout vert obligatoirement.

## 2. État d'avancement

Baseline : 306 tests → **≥ 430 tests verts** actuellement (compter
`uv run --no-sync pytest -q`), mypy strict clean, ruff clean.

### Terminé
- **C1 (P0 complet)** :
  - C1.1 Fusion d'alias (`prepass/reduce.py`) : variantes orthographiques par règle
    (clé compacte), fusions par contenance **toujours validées par LLM** (`Han`/`Hannah`
    non fusionnés). Alias multi-formes persistés ; `entity_id` dérivé de la clé compacte.
  - C1.2 Résumés arc/œuvre (`prepass/summaries.py`) + fix consommateur `_arc_summary`.
  - C1.3 Coûts réels (`pricing` dans `models.yaml`, `estimate_cost` réel).
  - C1.4 Journalisation des échecs LLM (`status="error"`, `find_llm_call` préfère `ok`).
  - C1.5 `qa/term_check.py` (modes `exact/inflectable/preferred`, `TermRules` par profil).
  - C1.6 Matrice d'appel (`address_forms` extrait, `persist_address_rules`, migration 0005).
- **Provenance** : migration **0007** (`llm_calls.bible_version`) : version de bible
  effective par appel (invariant 9).
- **Correctifs F** : symétrie batch/sync (tool-calling + `message_content` partagé +
  repli/retries), `_freeze` journal append-only (`run_id#n`, `bible_version` calculée),
  prompts v3 avec `Langue de sortie` déclarée (templates v3 + prompts Python, y compris
  les sondes de contamination ; `config.prompts_version == "v3"`),
  `MAX_ARC_SIZE` tenu, `persist_facts` par variante, couverture judge/council.
- **C2.2 Routage adaptatif + B3** (design §3, implémenté 18/10/2026) :
  - Tables `entity_relations` + `segment_risks` (migration **0006**, append-only,
    versions 1..n par couple/segment, `auteur`), `reduce.persist_relations`/
    `persist_risks` (formes résolues via la carte canonique, IDs hallucinés ignorés,
    idempotence couple/segment déjà présent), chargées via `load_bible` (voie unique).
  - Bloc `REPÈRES DE TRADUCTION` dans `_block_entities` (relations + risques de la
    fenêtre, a-date) — donc visible aussi par `repair.build_repair_messages` (blocks[2]).
  - Refs relation (subject, object, version) + risque (segment_id, version) dans
    `_context_hash` **et** reproduites par `_recompute_hash` (invariant 6).
  - Signal de difficulté (`is_hard_window` : poem/system OU risques persistés) →
    `escalate_effort` (`llm/roles.py`, échelle None/low/mid → high, high → xhigh,
    `thinking: false` = kill-switch) ; spec effectif dans les clés + `context_hash` ;
    override `reasoning_effort` par appel sur `gateway.complete`/`complete_text`.
    `scene.risk_segments` (post-analyse) n'escalade que la réparation.
  - `find_stale_chapters`/`invalidate_stale` prennent `translator_cfg: RoleConfig`
    (reproduction du spec escaladé par fenêtre — sinon invalidation de masse).
- **C2.3** Détection d'omission (`qa/omission.py`, ratio vs médiane de fenêtre).
- **C2.1 Juge multi-pass + calibration** (18/10/2026) :
  - `qa/judge.py` : N passes (`Settings.judge_passes` défaut 3, `judge_passes_reinforced`
    10 sur fenêtres à enjeu), amorces distinctes (angle tournant), agrégation
    majorité stricte des issues (vote `segment_id/category/severity`, description de la
    1re passe) + confiance médiane ; `judge_key` par passe (index dans la clé) ;
    `JudgePass` (spec épinglé + clé + confiance) persisté dans `qa_results.checks`.
  - `evaluation/calibration.py` : JSONL annoté (≥ 30 segments, champ optionnel `checks` =
    contrôles déterministes du segment transmis à `routing.route` — règle opérationnelle
    complète, un échec déterministe force `repair` avant le juge), accord (exactitude +
    kappa de Cohen — `indéfini` (`None`) si classe unique — + confusion),
    `suggest_confidence_threshold` ; `routing.route` paramétrable en seuil ; CLI
    `factory calibrate`.
- **C2.4 Bench stratifié + contamination** (18/10/2026) :
  - `evaluation/bench.py` : `sample_stratified` (**fenêtre contiguë** de chapitres —
    continuité narrative — choisie pour couvrir les strates dialogue/action/poésie/
    système/lore dense, densité d'entités via table d'alias, multilingue, déterministe),
    sondes réparties par tourniquet sur les chapitres (`_probe_segments`), rapport
    strates/sondes/avertissements ; coût des sondes **isolé** (`probe_cost_usd`, hors
    `cost_usd`/extrapolation).
  - `evaluation/contamination.py` : substitution d'entités (pseudonymes déterministes
    **du profil de langue source**, chute de confiance) + reconstruction des noms
    masqués (trou = `name_mask` du profil source, sans contexte de bible) ; prompts de
    sonde déclarant la langue de sortie ; clés d'idempotence sur IDs de segment +
    versions ; avertissement **TÉMOIN CONTAMINÉ** (`--witness`).
- **Transversal** : vérif « clés sur IDs/versions » par diff (résultat dans
  `docs/CHECKLIST-sota.md`) — exceptions assumées `reduce-alias`/`reduce-type`
  (formes compactes avant création d'entités, C1.1).

### Étapes opérateur restantes (hors code)
- Mesure d'accord juge/humain sur jeu annoté en aveugle (≥ 30 segments, témoin peu
  diffusé) → recalibrage manuel de `routing.CONFIDENCE_THRESHOLD` (`factory calibrate`).
- Pilote coût 100 chapitres (`factory bench --witness` sur le témoin) avec tarifs réels.

### À faire (hors périmètre P1)
- C3 (SOTA avancé, P2) : raffinement ancré source, exemplaires de style, QE de triage,
  métriques littéraires — voir `docs/rapport-audit-sota.md` §5.

## 3. C2.2 — design (implémenté ; conservé comme référence)

Écarts traités : C1 (routage adaptatif) + B3 (relations/risks du pré-passe consommés).

**Signal de difficulté** (décidé AVANT `assemble_context` — voir pièges §5) :
segments `poem`/`system` dans la fenêtre **OU** notes de risque du pré-passe
persistées pour la fenêtre. `scene.risk_segments` (post-analyse) ne peut
escalader que la **réparation** (arrive après l'assemblage).

**Action** : escalade d'effort sur le rôle `translator` (échelle : None/low/mid →
`high`, `high` → `xhigh`, `xhigh` inchangé). Le `RoleConfig` escaladé
(`replace(cfg, reasoning_effort=...)`) donne le **spec effectif** qui entre dans
`translation_key`, `translation_row_key`, `repair_key` et `assemble_context(
translator_model=...)` → invariant 6 satisfait (clé ≠ passe basse).
`reasoning_params` enverra alors `enable_thinking` + `reasoning_effort` — c'est
voulu (dépenser le raisonnement là où il compte) ; si `thinking is False`
explicite, ne pas escalader (respecter le kill-switch opérateur).

**Override par appel** : `LlmGateway.complete()` et `translate_window`/`repair_window`
reçoivent un `reasoning_effort: str | None = None` qui fait
`replace(role_cfg, reasoning_effort=...)` dans `_complete` avant
`reasoning_params` (le gateway résout le rôle en interne — pas d'autre voie).

**Consommation B3** : **implémentée** (18/10/2026 — voir §2 « C2.2 »). Les
expositions `ChapterExtraction.relations` (`ExtractedRelation`) et `.risks`
(`RiskNote`) ne sont plus jetées : `reduce.persist_relations`/`persist_risks`
les écrivent dans `entity_relations`/`segment_risks` (migration **0006**,
append-only, versions 1..n, `auteur="prepass"`), `persist.load_bible` les
charge (voie unique qui alimente `assemble_context` **et**
`audit/invalidation._recompute_hash`), le bloc `REPÈRES DE TRADUCTION`
(`assembler._block_entities`, blocks[2] — donc visible par
`repair.build_repair_messages`) les rend, et `_context_hash` **et**
`_recompute_hash` incluent les refs (relation (a,b,version), risk
(segment_id, version)) — invariant 6 tenu. La fiche de signatures ci-dessous
reste la référence de reprise.

Fichiers clés pour C2.2 (signatures) :
- `translation/pipeline.py` — `_translate_chapter(session, work, bible, alias_index,
  chapter, *, gateway, settings, prompt_version, analyst_model, translator_model,
  judge_model, scene_prompt, translate_prompt, judge_prompt, repair_prompt)` ;
  ordre : window → `assemble_context` → `_is_finalized` → `analyze_scene` →
  `translate_window` → boucle QA/`repair_window` → persist. `run_translation` et
  l'entrée single-chapter passent les specs depuis `models.get(...).spec`.
- `translation/translator.py` — `translate_window(gateway, session, context, scene, *,
  translate_prompt, prompt_version, analyst_model, translator_model)` ; clé =
  `translation_key(context, analyst_model, translator_model)` ; messages =
  `stable_prefix + variable_blocks + scene_to_text(scene)` (dans le user message).
- `translation/repair.py` — `repair_window(..., failed_ids, translations, issues,
  failures, *, repair_prompt, prompt_version, translator_model, attempt)` ;
  `repair_key` inclut un digest des issues (`_issues_digest`).
- `llm/gateway.py` — `complete(..., idempotency_key, prompt_version, temperature,
  max_tokens, max_attempts)` ; `_complete` résout `role_cfg = self.models.get(role)` ;
  `reasoning_params(role_cfg)` ; `tool_for(schema, role)` pour le tool-calling.
- `context/assembler.py` — `assemble_context(*, window, bible, alias_index, arc,
  arc_summary, continuity, translator_model, prompt_version, core_limit)` → 5 blocs ;
  `_context_hash(window, present, decisions, address_rules, continuity,
  bible_version, prompt_version, translator_model)`.
- `audit/invalidation.py` — `_recompute_hash(...)` reconstruit un `Continuity` puis
  rappelle `assemble_context` avec les mêmes entrées.

## 4. Pièges connus (importants)

- **PowerShell casse les scripts inline** avec accents/crochets/quotes
  (`python -c "..."` → SyntaxError/ParserError). Méthode fiable : écrire le script
  dans `<local-repo>\AppData\Local\Temp\kilo\*.py` avec l'outil `write`, puis
  `uv run --no-sync python <script>`. Idem pour les patches multi-lignes.
- **Ruff** impose `zip(..., strict=...)` explicite (B905) et 110 col. max (E501).
- Les avertissements pytest « aucun tarif configuré pour le modèle `m/…` » sont
  attendus (les stubs de test ne sont pas dans `pricing`) — pas des échecs.
- Les prompts de sortie structurée passent par **tool-calling** (`tool_for`) —
  ne pas revenir à `response_format: json_object` pour les schémas (F.1 a établi
  la symétrie batch/sync via `adapter.message_content`).
- **Piège de stub de test** : le prompt de scène (`prompts/v3/scene.md`) contient
  « guide de style » (description d'entrée) — les handlers qui branchent l'analyse
  de scène sur `"prépare la traduction" in system` ne la matchent **jamais**
  (`prépares` ≠ `prépare`) et la scène retombe sur la branche « guide de style »
  (SceneAnalysis vide par défaut pydantic). Détecter l'appel via le message
  utilisateur (`"Analyse la scène de la fenêtre source" in user`) — voir
  `tests/integration/test_translation_pipeline.py::_handler`.
- Les fichiers de prompts vivent dans `prompts/v3/` (v2 figé, v1 legacy) ;
  `Settings.prompts_version` renvoie `"v3"` — tout ajout de placeholder se fait
  dans v3 + `_format_prompts` (`translation/pipeline.py`).
- `Run.id` des manifests = `run_id#n` (F.2) — ne pas re-upserter.

## 5. Validation à chaque pas

```
uv run --no-sync pytest -q        # ≥ 430 verts (compter la sortie)
uv run --no-sync mypy             # strict, doit rester clean
uv run --no-sync ruff check src tests
```

## 6. Suite immédiate suggérée

Le périmètre P1 du rapport d'audit (A1, A3, A4, B3, C1) est couvert. Reste :
1. Étapes opérateur (§2) : mesure d'accord juge/humain + pilote coût 100 chapitres.
2. Mise à jour `docs/CHECKLIST.md` global (mention du rapport d'audit) si jalon M4+
   considéré clos.
3. C3 (P2) si repris : raffinement ancré source (`translation/refine.py`), exemplaires
   de style (bloc 4bis + refs dans `_context_hash`), QE de triage — conçus dans
   `docs/rapport-audit-sota.md` §5.

Docs de référence : `docs/rapport-audit-sota.md` (le rapport), `docs/CHECKLIST-sota.md`
(la checklist), `docs/plan-webui.md` (webui — hors périmètre actuel), `AGENTS.md`.
